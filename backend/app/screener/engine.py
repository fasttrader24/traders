"""ScreenerEngine - hybrid WebSocket multi-coin density scanner.

Architecture:
  1. REST (every 5 min): exchangeInfo + ticker/24hr for symbol list,
     depth snapshots for initial orderbook state.
  2. WebSocket Combined Stream (continuous): depth@100ms, aggTrade, kline_1m
     for all symbols. Maintains in-memory L2Orderbook per symbol.
  3. Local Processing (every 1 second): scan all in-memory orderbooks for
     walls, compute density lifetime/corrosion, BTC correlation, passing volume.
     Publish to Redis -> WebSocket -> Frontend.

This eliminates REST rate limit bottlenecks and provides 1-second real-time
updates for scalping. A single WebSocket connection can carry up to 1024
streams (~340 symbols x 3 streams). We split into multiple connections
if needed.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

import websockets
from websockets.asyncio.client import connect as ws_connect

from app.utils.http import fetch_json_safe

from app.config import settings
from app.connectors.models import BookLevel, NormalizedBookUpdate
from app.marketdata.orderbook import L2Orderbook
from app.proxy.router import proxy_router
from app.utils.logging import get_logger
from app.utils.redis import get_json, get_redis, publish, set_json

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Tunable constants
# ---------------------------------------------------------------------------
SCAN_INTERVAL_S = 1             # scan all books every 1 second
SYMBOL_REFRESH_S = 300          # refresh symbol list every 5 min
MAX_COINS = 400                 # max coins to scan (by 24h volume)
SNAPSHOT_DEPTH = 100            # orderbook levels to fetch per symbol
WALL_MULT = 5.0                 # level is a "wall" if size > WALL_MULT * median
WALL_MIN_USD = 50_000           # minimum USD value for a density to count
BTC_CORR_WINDOW = 60            # 60 data points for correlation
VOL_WINDOW_S = 1800             # 30-min rolling window for passing volume
VOL_BUCKET_S = 300              # 5-min buckets
CORROSION_LOOKBACK_S = 1800     # 30-min activity for corrosion estimate
DENSITY_EXPIRY_S = 600          # drop density if not seen for 10 min
MAX_STREAMS_PER_CONN = 150      # max streams per WebSocket connection (50 symbols × 3)
STREAMS_PER_SYMBOL = 3          # depth@100ms, aggTrade, kline_1m
WS_MAX_BACKOFF = 10.0           # max reconnect backoff (seconds)
SNAPSHOT_BATCH_SIZE = 10        # symbols per snapshot fetch batch
SNAPSHOT_BATCH_DELAY = 1.0      # seconds between snapshot batches

# Redis pub/sub channels (same format as MarketDataEngine so the WS Hub
# maps them to book.{symbol}, trades.{symbol}, kline.{symbol}, metrics.{symbol})
CH_BOOK = "md.{symbol}.book"
CH_TRADES = "md.{symbol}.trades"
CH_KLINE = "md.{symbol}.kline"
CH_METRICS = "md.{symbol}.metrics"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class Density:
    """A single large limit order detected in the book."""

    side: str          # "bid" or "ask"
    price: float
    size: float        # base asset quantity
    value_usd: float
    first_seen: float  # unix ts
    last_seen: float
    peak_size: float
    history: list[tuple[float, float]] = field(default_factory=list)  # (ts, size)

    def to_dict(self) -> dict[str, Any]:
        return {
            "side": self.side,
            "price": self.price,
            "size": self.size,
            "value_usd": self.value_usd,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "peak_size": self.peak_size,
            "lifetime_min": round((self.last_seen - self.first_seen) / 60.0, 1),
        }


@dataclass(slots=True)
class CoinRow:
    """One row in the screener table for a single coin."""

    symbol: str
    price: float
    change_pct: float
    s_long: float          # largest bid wall value (USD)
    s_short: float         # largest ask wall value (USD)
    densities: list[dict]
    density_count: int
    density_lifetime_min: float
    corrosion_time_min: float
    btc_correlation: float
    passing_volume_usd: float
    candles: list[dict]    # last 5 candles
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------
class ScreenerEngine:
    """Hybrid WebSocket screener -- scans ALL Binance USDT pairs in real-time."""

    def __init__(self) -> None:
        self._running = False
        self._symbols: list[str] = []
        # symbol -> L2Orderbook (in-memory, maintained by WebSocket diffs)
        self._books: dict[str, L2Orderbook] = {}
        # symbol -> list[Density]
        self._densities: dict[str, list[Density]] = {}
        # symbol -> deque of (ts, price) for BTC correlation
        self._price_history: dict[str, deque[tuple[float, float]]] = {}
        # symbol -> deque of (ts, volume_usd) for passing volume
        self._trade_volume: dict[str, deque[tuple[float, float]]] = {}
        # symbol -> last 5 candles
        self._candles: dict[str, list[dict]] = {}
        # symbol -> last price
        self._last_price: dict[str, float] = {}
        # symbols that have a depth snapshot applied
        self._snapshots_fetched: set[str] = set()
        # tasks
        self._ws_tasks: list[asyncio.Task] = []
        self._scan_task: asyncio.Task | None = None
        self._refresh_task: asyncio.Task | None = None
        # message counter for monitoring
        self._msg_count: int = 0
        # latest trade/kline per symbol (for per-symbol publishing to WS Hub)
        self._latest_trade: dict[str, dict] = {}
        self._latest_kline: dict[str, dict] = {}

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        # Start refresh loop (fetches symbols, opens WS, fetches snapshots)
        self._refresh_task = asyncio.create_task(self._refresh_loop())
        # Start 1-second scan loop
        self._scan_task = asyncio.create_task(self._scan_loop())
        log.info("screener.started")

    async def stop(self) -> None:
        self._running = False
        all_tasks = list(self._ws_tasks)
        if self._scan_task:
            all_tasks.append(self._scan_task)
        if self._refresh_task:
            all_tasks.append(self._refresh_task)
        for t in all_tasks:
            t.cancel()
        for t in all_tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
        self._ws_tasks.clear()
        self._scan_task = None
        self._refresh_task = None
        log.info("screener.stopped")

    # ------------------------------------------------------------------ refresh loop
    async def _refresh_loop(self) -> None:
        """Every 5 min: refresh symbol list, manage WebSocket connections,
        fetch depth snapshots for new symbols."""
        while self._running:
            try:
                await self._refresh_symbols_and_connect()
            except Exception as e:  # noqa: BLE001
                log.warning("screener.refresh.error", error=str(e))
            await asyncio.sleep(SYMBOL_REFRESH_S)

    async def _refresh_symbols_and_connect(self) -> None:
        """Fetch symbol list, open/reopen WebSocket connections, fetch snapshots."""
        old_symbols = set(self._symbols)
        await self._refresh_symbols()
        new_symbols = set(self._symbols) - old_symbols
        removed_symbols = old_symbols - set(self._symbols)

        if not self._symbols:
            return

        # Create L2Orderbook instances for new symbols
        for sym in self._symbols:
            if sym not in self._books:
                self._books[sym] = L2Orderbook(sym, max_levels=500)

        # Clean up removed symbols
        for sym in removed_symbols:
            self._books.pop(sym, None)
            self._densities.pop(sym, None)
            self._price_history.pop(sym, None)
            self._trade_volume.pop(sym, None)
            self._candles.pop(sym, None)
            self._last_price.pop(sym, None)
            self._snapshots_fetched.discard(sym)

        # Only restart WebSocket connections if symbol list changed or no connections
        if new_symbols or removed_symbols or not self._ws_tasks:
            # Cancel old WS tasks
            for t in self._ws_tasks:
                t.cancel()
            for t in self._ws_tasks:
                try:
                    await t
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001
                    pass
            self._ws_tasks.clear()

            # Split symbols into chunks for multiple connections
            symbols_per_conn = MAX_STREAMS_PER_CONN // STREAMS_PER_SYMBOL
            chunks = [
                self._symbols[i : i + symbols_per_conn]
                for i in range(0, len(self._symbols), symbols_per_conn)
            ]
            for chunk in chunks:
                task = asyncio.create_task(self._ws_loop(chunk))
                self._ws_tasks.append(task)

        # Fetch depth snapshots for symbols that don't have one yet
        to_fetch = new_symbols if new_symbols else set(self._symbols)
        await self._fetch_snapshots(to_fetch)

    async def _refresh_symbols(self) -> None:
        """Fetch all USDT spot trading pairs from Binance exchangeInfo + 24h ticker."""
        try:
            info, err = await fetch_json_safe(
                f"{settings.binance_rest}/api/v3/exchangeInfo", timeout=15.0
            )
            if err or not isinstance(info, dict):
                raise RuntimeError(f"exchangeInfo: {err or 'invalid response'}")

            usdt_symbols = [
                s["symbol"]
                for s in info.get("symbols", [])
                if s.get("quoteAsset") == "USDT"
                and s.get("status") == "TRADING"
                and s.get("isSpotTradingAllowed", True)
            ]

            tickers, err2 = await fetch_json_safe(
                f"{settings.binance_rest}/api/v3/ticker/24hr", timeout=15.0
            )
            if err2 or not isinstance(tickers, list):
                raise RuntimeError(f"ticker/24hr: {err2 or 'invalid response'}")

            vol_map: dict[str, float] = {}
            for t in tickers:
                sym = t.get("symbol", "")
                if sym in usdt_symbols:
                    try:
                        vol_map[sym] = float(t.get("quoteVolume", 0))
                    except (ValueError, TypeError):
                        pass

            ranked = sorted(vol_map.items(), key=lambda x: x[1], reverse=True)
            self._symbols = [s for s, _ in ranked[:MAX_COINS]]
            log.info("screener.symbols.refreshed", count=len(self._symbols))
        except Exception as e:  # noqa: BLE001
            log.warning("screener.symbols.error", error=str(e))
            if not self._symbols:
                self._symbols = list(settings.default_symbols)

    # ------------------------------------------------------------------ WebSocket
    async def _ws_loop(self, symbols: list[str]) -> None:
        """Maintain a WebSocket connection with reconnect backoff."""
        backoff = 1.0
        while self._running:
            try:
                await self._connect_and_listen(symbols)
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "screener.ws.error",
                    error=str(e),
                    backoff=round(backoff, 2),
                    symbols=len(symbols),
                )
                await proxy_router.report_failure(await proxy_router.current())
                await asyncio.sleep(backoff + random.uniform(0, 0.5))
                backoff = min(backoff * 2, WS_MAX_BACKOFF)

    async def _connect_and_listen(self, symbols: list[str]) -> None:
        """Connect to Binance /ws, send SUBSCRIBE, process messages."""
        sock_factory = await proxy_router.ws_socket_factory()
        connect_kwargs: dict = {
            "ping_interval": 20,
            "ping_timeout": 10,
            "max_size": 2 ** 24,
        }
        if sock_factory is not None:
            connect_kwargs["sock"] = sock_factory

        url = settings.binance_ws  # wss://stream.binance.com:9443/ws
        async with ws_connect(url, **connect_kwargs) as ws:  # type: ignore[arg-type]
            # Send SUBSCRIBE for all streams
            streams: list[str] = []
            for sym in symbols:
                s = sym.lower()
                streams.extend([
                    f"{s}@depth@100ms",
                    f"{s}@aggTrade",
                    f"{s}@kline_1m",
                ])
            await ws.send(json.dumps({
                "method": "SUBSCRIBE",
                "params": streams,
                "id": 1,
            }))
            log.info(
                "screener.ws.connected",
                symbols=len(symbols),
                streams=len(streams),
            )
            await proxy_router.report_success(await proxy_router.current())

            async for raw in ws:
                if not self._running:
                    break
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                self._on_ws_message(msg)

    def _on_ws_message(self, msg: dict) -> None:
        """Dispatch WebSocket message to appropriate handler."""
        self._msg_count += 1

        # Skip subscription responses
        if "result" in msg:
            return
        # Skip error responses
        if "error" in msg:
            log.warning("screener.ws.subscribe_error", error=msg.get("error"))
            return

        # Handle both wrapped (combined stream) and unwrapped (raw /ws) formats
        data = msg.get("data", msg)
        event_type = data.get("e")
        if event_type is None:
            return

        if event_type == "depthUpdate":
            self._handle_depth(data)
        elif event_type == "aggTrade":
            self._handle_trade(data)
        elif event_type == "kline":
            self._handle_kline(data)

    def _handle_depth(self, data: dict) -> None:
        """Apply depth diff to in-memory L2Orderbook."""
        symbol = data.get("s", "")
        book = self._books.get(symbol)
        if book is None:
            return

        bids = [BookLevel(price=float(p), size=float(q)) for p, q in data.get("b", [])]
        asks = [BookLevel(price=float(p), size=float(q)) for p, q in data.get("a", [])]
        if not bids and not asks:
            return

        update = NormalizedBookUpdate(
            exchange="binance",
            symbol=symbol,
            ts_ms=data.get("E", 0),
            bids=bids,
            asks=asks,
            last_update_id=data.get("u"),
            is_snapshot=False,
        )
        book.apply(update)

    def _handle_trade(self, data: dict) -> None:
        """Record trade for passing volume and price history."""
        symbol = data.get("s", "")
        try:
            price = float(data.get("p", 0))
            size = float(data.get("q", 0))
        except (ValueError, TypeError):
            return
        ts_ms = data.get("T", 0)
        if price <= 0 or size <= 0:
            return

        now = ts_ms / 1000.0
        # Record price for correlation
        hist = self._price_history.setdefault(symbol, deque(maxlen=BTC_CORR_WINDOW))
        hist.append((now, price))
        self._last_price[symbol] = price

        # Accumulate passing volume (USD)
        vol_usd = price * size
        vol_deque = self._trade_volume.setdefault(symbol, deque(maxlen=10000))
        vol_deque.append((now, vol_usd))

        # Store latest trade for per-symbol publishing
        self._latest_trade[symbol] = {
            "symbol": symbol,
            "price": price,
            "size": size,
            "side": "sell" if data.get("m", False) else "buy",
            "ts": ts_ms,
        }

    def _handle_kline(self, data: dict) -> None:
        """Update candles from kline stream."""
        symbol = data.get("s", "")
        k = data.get("k", {})
        if not k:
            return

        try:
            open_price = float(k.get("o", 0))
            close_price = float(k.get("c", 0))
        except (ValueError, TypeError):
            return

        open_time = k.get("t", 0)
        is_closed = k.get("x", False)
        candle = {
            "open_time": open_time,
            "open": open_price,
            "high": float(k.get("h", 0)),
            "low": float(k.get("l", 0)),
            "close": close_price,
            "volume": float(k.get("v", 0)),
            "change_pct": round(
                ((close_price - open_price) / open_price) * 100.0, 2
            ) if open_price > 0 else 0.0,
        }

        candles = self._candles.setdefault(symbol, [])
        # Update last candle if same open time, else append
        if candles and candles[-1].get("open_time") == open_time:
            candles[-1] = candle
        else:
            # Check if this candle already exists (out of order)
            found = False
            for i, c in enumerate(candles):
                if c.get("open_time") == open_time:
                    candles[i] = candle
                    found = True
                    break
            if not found:
                candles.append(candle)
            if len(candles) > 200:
                self._candles[symbol] = candles[-200:]

        # Also record price from kline close for correlation
        if close_price > 0:
            now = k.get("T", 0) / 1000.0
            hist = self._price_history.setdefault(symbol, deque(maxlen=BTC_CORR_WINDOW))
            hist.append((now, close_price))
            self._last_price[symbol] = close_price

        # Store latest kline for per-symbol publishing
        self._latest_kline[symbol] = {
            "symbol": symbol,
            "open_time": open_time,
            "open": open_price,
            "high": float(k.get("h", 0)),
            "low": float(k.get("l", 0)),
            "close": close_price,
            "volume": float(k.get("v", 0)),
            "closed": is_closed,
            "interval": "1m",
        }

    # ------------------------------------------------------------------ snapshots
    async def _fetch_snapshots(self, symbols: set[str]) -> None:
        """Fetch depth snapshots + initial candles for symbols in batches."""
        to_fetch = [s for s in symbols if s not in self._snapshots_fetched]
        if not to_fetch:
            return

        log.info("screener.snapshots.fetching", count=len(to_fetch))
        for i in range(0, len(to_fetch), SNAPSHOT_BATCH_SIZE):
            batch = to_fetch[i : i + SNAPSHOT_BATCH_SIZE]
            results = await asyncio.gather(
                *(self._fetch_snapshot(s) for s in batch),
                return_exceptions=True,
            )
            for sym, res in zip(batch, results):
                if isinstance(res, Exception):
                    log.debug("screener.snapshot.error", symbol=sym, error=str(res))
                else:
                    self._snapshots_fetched.add(sym)
            await asyncio.sleep(SNAPSHOT_BATCH_DELAY)
        fetched = len(self._snapshots_fetched & set(to_fetch))
        log.info("screener.snapshots.done", fetched=fetched, total=len(to_fetch))

    async def _fetch_snapshot(self, symbol: str) -> None:
        """Fetch depth snapshot + initial candles for one symbol."""
        # Depth snapshot
        book_data, err = await fetch_json_safe(
            f"{settings.binance_rest}/api/v3/depth"
            f"?symbol={symbol}&limit={SNAPSHOT_DEPTH}",
            timeout=10.0,
        )
        if err or not isinstance(book_data, dict):
            raise RuntimeError(f"depth: {err or 'invalid response'}")

        bids_raw = book_data.get("bids", [])
        asks_raw = book_data.get("asks", [])
        if not bids_raw or not asks_raw:
            return

        bids = [BookLevel(price=float(p), size=float(q)) for p, q in bids_raw]
        asks = [BookLevel(price=float(p), size=float(q)) for p, q in asks_raw]

        book = self._books.get(symbol)
        if book is None:
            book = L2Orderbook(symbol, max_levels=500)
            self._books[symbol] = book

        snapshot = NormalizedBookUpdate(
            exchange="binance",
            symbol=symbol,
            ts_ms=book_data.get("lastUpdateId", 0),
            bids=bids,
            asks=asks,
            last_update_id=book_data.get("lastUpdateId"),
            is_snapshot=True,
        )
        book.apply(snapshot)

        # Initial candles
        try:
            raw, kerr = await fetch_json_safe(
                f"{settings.binance_rest}/api/v3/klines"
                f"?symbol={symbol}&interval=1m&limit=200",
                timeout=10.0,
            )
            if kerr or not isinstance(raw, list):
                raise RuntimeError(f"klines: {kerr or 'invalid response'}")
            candles: list[dict] = []
            for k in raw:
                o = float(k[1])
                c = float(k[4])
                candles.append({
                    "open_time": k[0],
                    "open": o,
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": c,
                    "volume": float(k[5]),
                    "change_pct": round(((c - o) / o) * 100.0, 2) if o > 0 else 0.0,
                })
            self._candles[symbol] = candles

            # Publish historical candles to Redis so analytics modules
            # (orderblocks, liquidity, indicators) can detect patterns
            # immediately instead of waiting for real-time accumulation.
            from app.utils.redis import publish

            for c in candles:
                await publish(
                    f"md.{symbol}.kline",
                    {
                        "symbol": symbol,
                        "open_time": c["open_time"],
                        "open": c["open"],
                        "high": c["high"],
                        "low": c["low"],
                        "close": c["close"],
                        "volume": c["volume"],
                        "closed": True,
                        "interval": "1m",
                    },
                )
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ scan loop
    async def _scan_loop(self) -> None:
        """Every 1 second: scan all in-memory orderbooks and publish."""
        while self._running:
            try:
                await self._scan_all()
            except Exception as e:  # noqa: BLE001
                log.warning("screener.scan.error", error=str(e))
            await asyncio.sleep(SCAN_INTERVAL_S)

    async def _scan_all(self) -> None:
        """Scan all in-memory orderbooks for walls and publish results."""
        now = time.time()
        rows: list[CoinRow] = []

        for symbol in self._symbols:
            book = self._books.get(symbol)
            if book is None or not book._has_snapshot:
                continue

            best_bid = book.best_bid()
            best_ask = book.best_ask()
            if best_bid is None or best_ask is None:
                continue

            mid = (best_bid + best_ask) / 2.0
            if mid <= 0:
                continue

            # Detect walls from top levels
            bids = book.top_bids(SNAPSHOT_DEPTH)
            asks = book.top_asks(SNAPSHOT_DEPTH)
            bid_walls = self._detect_walls(bids, "bid", mid)
            ask_walls = self._detect_walls(asks, "ask", mid)

            # Update density tracking
            self._update_densities(symbol, bid_walls + ask_walls, now)
            self._prune_densities(symbol, now)

            # BTC correlation
            btc_corr = self._compute_correlation(symbol)

            # Passing volume
            passing_vol = self._compute_passing_volume(symbol, now)

            # Candles
            candles = self._candles.get(symbol, [])

            # Change %
            change_pct = 0.0
            if candles:
                first_open = candles[0].get("open", mid)
                if first_open > 0:
                    change_pct = ((mid - first_open) / first_open) * 100.0

            densities = self._densities.get(symbol, [])
            density_dicts = [d.to_dict() for d in densities]
            s_long = max((d.value_usd for d in densities if d.side == "bid"), default=0.0)
            s_short = max((d.value_usd for d in densities if d.side == "ask"), default=0.0)
            lifetime = max((d.to_dict()["lifetime_min"] for d in densities), default=0.0)
            corrosion = self._estimate_corrosion(symbol, now)

            row = CoinRow(
                symbol=symbol,
                price=mid,
                change_pct=round(change_pct, 2),
                s_long=round(s_long, 2),
                s_short=round(s_short, 2),
                densities=density_dicts,
                density_count=len(densities),
                density_lifetime_min=round(lifetime, 1),
                corrosion_time_min=round(corrosion, 1),
                btc_correlation=round(btc_corr, 2),
                passing_volume_usd=round(passing_vol, 2),
                candles=candles[-5:] if candles else [],
                updated_at=now,
            )
            rows.append(row)

        # Sort by total density value descending
        rows.sort(key=lambda r: r.s_long + r.s_short, reverse=True)

        payload = {
            "coins": [r.to_dict() for r in rows],
            "total_coins": len(rows),
            "scanned_at": now,
        }

        # Cache + publish (short TTL since we publish every 1s)
        await set_json("screener:results", payload, ttl=5)
        await publish("screener.scan", payload)
        log.info("screener.scan.complete", coins=len(rows), msgs=self._msg_count)

        # ----------------------------------------------------------------
        # Publish per-symbol data for symbols with active WS subscribers
        # AND symbols with active signals (so the signal engine can track
        # SL/TP even when no one is viewing that coin on the dashboard).
        # ----------------------------------------------------------------
        try:
            from app.api.ws.hub import ws_hub
            active_symbols = ws_hub.get_active_symbols()
        except Exception:  # noqa: BLE001
            active_symbols = set()

        # Add symbols that have active signals so the signal engine
        # receives kline/trade updates for SL/TP tracking.
        try:
            from app.signals.engine import signal_engine
            for sig in signal_engine.get_active_signals():
                active_symbols.add(sig.symbol)
        except Exception:  # noqa: BLE001
            pass

        for symbol in active_symbols:
            book = self._books.get(symbol)
            if book is None or not book._has_snapshot:
                continue

            # Publish orderbook snapshot
            snap = book.snapshot_dict(depth=20)
            await publish(CH_BOOK.format(symbol=symbol), snap)
            await set_json(f"book:{symbol}", snap, ttl=5)

            # Publish metrics
            m = book.metrics()
            if m is not None:
                metrics_payload = {
                    "symbol": symbol,
                    "ts": book.ts_ms,
                    "mid": m.mid,
                    "spread": m.spread,
                    "best_bid": m.best_bid,
                    "best_ask": m.best_ask,
                    "bid_volume": m.bid_volume,
                    "ask_volume": m.ask_volume,
                    "imbalance": m.imbalance,
                    "walls": m.walls,
                }
                await publish(CH_METRICS.format(symbol=symbol), metrics_payload)
                await set_json(f"metrics:{symbol}", metrics_payload, ttl=5)

            # Publish latest kline
            kline = self._latest_kline.get(symbol)
            if kline:
                await publish(CH_KLINE.format(symbol=symbol), kline)
                await set_json(f"kline:{symbol}", kline, ttl=5)

            # Publish latest trade
            trade = self._latest_trade.get(symbol)
            if trade:
                await publish(CH_TRADES.format(symbol=symbol), trade)
                await set_json(f"trade:{symbol}", trade, ttl=5)

    # ------------------------------------------------------------------ wall detection
    @staticmethod
    def _detect_walls(
        levels: list[tuple[float, float]],
        side: str,
        mid: float,
    ) -> list[Density]:
        """Detect large limit orders (walls) in one side of the book."""
        if not levels:
            return []
        sizes = [q for _, q in levels if q > 0]
        if not sizes:
            return []
        sorted_sizes = sorted(sizes)
        n = len(sorted_sizes)
        median = sorted_sizes[n // 2] if n % 2 == 1 else (sorted_sizes[n // 2 - 1] + sorted_sizes[n // 2]) / 2
        if median <= 0:
            return []

        threshold = median * WALL_MULT
        now = time.time()
        walls: list[Density] = []
        for price, size in levels:
            if size >= threshold:
                value_usd = size * price
                if value_usd >= WALL_MIN_USD:
                    walls.append(
                        Density(
                            side=side,
                            price=price,
                            size=size,
                            value_usd=value_usd,
                            first_seen=now,
                            last_seen=now,
                            peak_size=size,
                            history=[(now, size)],
                        )
                    )
        return walls

    # ------------------------------------------------------------------ density tracking
    def _update_densities(self, symbol: str, new_walls: list[Density], now: float) -> None:
        """Merge newly detected walls into tracked densities (match by price proximity)."""
        existing = self._densities.setdefault(symbol, [])
        used: set[int] = set()

        for wall in new_walls:
            matched = False
            for i, dens in enumerate(existing):
                if i in used:
                    continue
                # match if within 0.05% of price
                if dens.side == wall.side and abs(dens.price - wall.price) / wall.price < 0.0005:
                    dens.last_seen = now
                    dens.size = wall.size
                    dens.value_usd = wall.value_usd
                    dens.peak_size = max(dens.peak_size, wall.size)
                    dens.history.append((now, wall.size))
                    # keep history bounded
                    if len(dens.history) > 120:
                        dens.history = dens.history[-120:]
                    used.add(i)
                    matched = True
                    break
            if not matched:
                existing.append(wall)

    def _prune_densities(self, symbol: str, now: float) -> None:
        """Remove densities that haven't been seen recently."""
        densities = self._densities.get(symbol, [])
        self._densities[symbol] = [
            d for d in densities if (now - d.last_seen) < DENSITY_EXPIRY_S
        ]

    def _estimate_corrosion(self, symbol: str, now: float) -> float:
        """Estimate time-to-corrode (minutes) based on 30-min activity.

        If the density size is shrinking, estimate how long until it's gone.
        """
        densities = self._densities.get(symbol, [])
        if not densities:
            return 0.0

        min_corrosion = 999.0
        for d in densities:
            if len(d.history) < 2:
                continue
            # look at last 30 min of history
            cutoff = now - CORROSION_LOOKBACK_S
            recent = [(ts, sz) for ts, sz in d.history if ts >= cutoff]
            if len(recent) < 2:
                continue

            first_size = recent[0][1]
            last_size = recent[-1][1]
            elapsed_min = (recent[-1][0] - recent[0][0]) / 60.0
            if elapsed_min <= 0 or first_size <= 0:
                continue

            size_change = last_size - first_size
            if size_change < 0:
                # shrinking: estimate time to reach 0
                rate = abs(size_change) / elapsed_min  # size per minute
                if rate > 0:
                    corrosion = last_size / rate
                    min_corrosion = min(min_corrosion, corrosion)
            else:
                # growing or stable: long corrosion time
                min_corrosion = min(min_corrosion, 60.0)

        return min_corrosion if min_corrosion < 999 else 0.0

    # ------------------------------------------------------------------ BTC correlation
    def _compute_correlation(self, symbol: str) -> float:
        """Compute Pearson correlation between symbol and BTCUSDT."""
        if symbol == "BTCUSDT":
            return 100.0

        sym_hist = self._price_history.get(symbol)
        btc_hist = self._price_history.get("BTCUSDT")
        if not sym_hist or not btc_hist:
            return 0.0
        if len(sym_hist) < 10 or len(btc_hist) < 10:
            return 0.0

        # align by taking the most recent N points
        n = min(len(sym_hist), len(btc_hist))
        sym_prices = [p for _, p in list(sym_hist)[-n:]]
        btc_prices = [p for _, p in list(btc_hist)[-n:]]

        # compute returns
        sym_returns = [
            (sym_prices[i] - sym_prices[i - 1]) / sym_prices[i - 1]
            for i in range(1, len(sym_prices))
            if sym_prices[i - 1] > 0
        ]
        btc_returns = [
            (btc_prices[i] - btc_prices[i - 1]) / btc_prices[i - 1]
            for i in range(1, len(btc_prices))
            if btc_prices[i - 1] > 0
        ]

        m = min(len(sym_returns), len(btc_returns))
        if m < 5:
            return 0.0

        sym_r = sym_returns[-m:]
        btc_r = btc_returns[-m:]
        n2 = float(m)
        mean_s = sum(sym_r) / n2
        mean_b = sum(btc_r) / n2

        cov = sum((s - mean_s) * (b - mean_b) for s, b in zip(sym_r, btc_r)) / n2
        var_s = sum((s - mean_s) ** 2 for s in sym_r) / n2
        var_b = sum((b - mean_b) ** 2 for b in btc_r) / n2

        if var_s <= 0 or var_b <= 0:
            return 0.0

        corr = cov / (var_s ** 0.5 * var_b ** 0.5)
        return corr * 100.0  # as percentage

    # ------------------------------------------------------------------ passing volume
    def _compute_passing_volume(self, symbol: str, now: float) -> float:
        """Max 5-min passing volume over the last 30 min."""
        vol_deque = self._trade_volume.get(symbol)
        if not vol_deque:
            return 0.0

        cutoff = now - VOL_WINDOW_S
        recent = [(ts, v) for ts, v in vol_deque if ts >= cutoff]
        if not recent:
            return 0.0

        # bucket into 5-min windows
        buckets: dict[int, float] = {}
        for ts, v in recent:
            bucket = int(ts // VOL_BUCKET_S)
            buckets[bucket] = buckets.get(bucket, 0.0) + v

        return max(buckets.values()) if buckets else 0.0

    # ------------------------------------------------------------------ REST helpers
    def get_symbols(self) -> list[str]:
        """Return the list of symbols currently being scanned."""
        return list(self._symbols)

    def get_orderbook(self, symbol: str) -> L2Orderbook | None:
        """Get the in-memory L2 orderbook for a symbol (maintained by WebSocket diffs)."""
        return self._books.get(symbol.upper())

    def get_latest_trade(self, symbol: str) -> dict | None:
        """Get the latest trade for a symbol."""
        return self._latest_trade.get(symbol.upper())

    def get_latest_kline(self, symbol: str) -> dict | None:
        """Get the latest kline for a symbol."""
        return self._latest_kline.get(symbol.upper())

    def get_metrics(self, symbol: str) -> dict | None:
        """Get orderbook metrics for a symbol."""
        book = self._books.get(symbol.upper())
        if book is None or not book._has_snapshot:
            return None
        m = book.metrics()
        if m is None:
            return None
        return {
            "symbol": symbol.upper(),
            "ts": book.ts_ms,
            "mid": m.mid,
            "spread": m.spread,
            "best_bid": m.best_bid,
            "best_ask": m.best_ask,
            "bid_volume": m.bid_volume,
            "ask_volume": m.ask_volume,
            "imbalance": m.imbalance,
            "walls": m.walls,
        }

    async def get_results(self) -> dict[str, Any]:
        """Get cached screener results (for REST)."""
        cached = await get_json("screener:results")
        if cached:
            return cached
        return {"coins": [], "total_coins": 0, "scanned_at": 0.0}

    async def get_symbol_detail(self, symbol: str) -> dict[str, Any] | None:
        """Get detailed screener data for a single symbol."""
        results = await self.get_results()
        for coin in results.get("coins", []):
            if coin.get("symbol") == symbol.upper():
                return coin
        return None


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------
screener_engine = ScreenerEngine()
