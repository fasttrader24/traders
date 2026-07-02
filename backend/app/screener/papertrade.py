"""PaperTradeEngine - simulates signal-based trades with $10/trade, 20x leverage.

Listens to ``signals.live`` Redis pub/sub channel. For each signal:
  - Opens a paper trade with $10 margin at 20x leverage ($200 position)
  - Tracks entry, stop loss, take profits
  - Monitors price via orderbook metrics to determine TP/SL hits
  - Records P&L when trade closes
  - Aggregates daily results for the dashboard

Results are published to ``papertrade.updates`` and cached under
``papertrade:results`` for REST reads.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.utils.logging import get_logger
from app.utils.redis import get_redis, publish, set_json, get_json

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
TRADE_MARGIN_USD = 10.0
LEVERAGE = 20
POSITION_SIZE_USD = TRADE_MARGIN_USD * LEVERAGE  # $200
MAX_OPEN_TRADES = 50
TRADE_TIMEOUT_S = 3600  # close trade after 1h if no TP/SL hit
PRICE_CHECK_INTERVAL_S = 5


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class PaperTrade:
    """A single simulated trade."""

    trade_id: str
    signal_id: str
    symbol: str
    side: str               # "long" or "short"
    entry_price: float
    stop_loss: float
    take_profits: list[float]
    margin_usd: float
    leverage: int
    position_size_usd: float
    status: str             # "open", "win", "loss", "timeout"
    exit_price: float
    pnl_usd: float
    pnl_pct: float
    opened_at: float
    closed_at: float
    strategy: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DailyStats:
    """Aggregated daily P&L statistics."""

    date: str               # YYYY-MM-DD
    total_trades: int
    wins: int
    losses: int
    timeouts: int
    win_rate: float
    total_pnl_usd: float
    total_pnl_pct: float
    best_trade_usd: float
    worst_trade_usd: float
    avg_trade_usd: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------
class PaperTradeEngine:
    """Simulates trades from signals and tracks P&L."""

    def __init__(self) -> None:
        self._running = False
        self._pubsub_task: asyncio.Task[None] | None = None
        self._price_task: asyncio.Task[None] | None = None
        self._open_trades: dict[str, PaperTrade] = {}  # trade_id -> trade
        self._closed_trades: list[PaperTrade] = []
        self._signal_prices: dict[str, float] = {}  # symbol -> latest price

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._load_state()
        self._pubsub_task = asyncio.create_task(self._listen_signals())
        self._price_task = asyncio.create_task(self._price_monitor())
        log.info("papertrade.started", margin=TRADE_MARGIN_USD, leverage=LEVERAGE)

    async def stop(self) -> None:
        self._running = False
        for task in (self._pubsub_task, self._price_task):
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await self._save_state()
        log.info("papertrade.stopped")

    # ------------------------------------------------------------------ signal listener
    async def _listen_signals(self) -> None:
        """Subscribe to signals.live and open paper trades."""
        r = get_redis()
        await r.execute_command("CONFIG", "SET", "notify-keyspace-events", "Kx")
        pubsub = r.pubsub()
        await pubsub.subscribe("signals.live")
        log.info("papertrade.listening", channel="signals.live")

        while self._running:
            try:
                msg = await pubsub.get_message(timeout=1.0)
                if msg and msg["type"] == "message":
                    data = msg["data"]
                    if isinstance(data, bytes):
                        data = data.decode()
                    payload = json.loads(data)
                    await self._open_trade(payload)
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                log.warning("papertrade.listen.error", error=str(e))
                await asyncio.sleep(1.0)

        await pubsub.unsubscribe("signals.live")

    # ------------------------------------------------------------------ open trade
    async def _open_trade(self, signal: dict) -> None:
        """Open a paper trade from a signal."""
        if len(self._open_trades) >= MAX_OPEN_TRADES:
            log.debug("papertrade.skip.max_open", count=len(self._open_trades))
            return

        symbol = signal.get("symbol", "")
        side = signal.get("side", "")
        if not symbol or side not in ("long", "short"):
            return

        signal_id = signal.get("id", signal.get("signal_id", ""))
        # skip if we already have an open trade for this signal
        for t in self._open_trades.values():
            if t.signal_id == signal_id:
                return

        entry_low = float(signal.get("entry_low", 0))
        entry_high = float(signal.get("entry_high", 0))
        stop_loss = float(signal.get("stop_loss", 0))
        take_profits_raw = signal.get("take_profits", [])
        take_profits = [float(tp) for tp in take_profits_raw if tp]

        if entry_low <= 0 or stop_loss <= 0:
            return

        entry_price = (entry_low + entry_high) / 2.0 if entry_high > 0 else entry_low
        if entry_price <= 0:
            return

        strategies = signal.get("strategies", [])
        strategy = strategies[0] if strategies else "unknown"

        trade = PaperTrade(
            trade_id=uuid.uuid4().hex[:12],
            signal_id=signal_id,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profits=take_profits,
            margin_usd=TRADE_MARGIN_USD,
            leverage=LEVERAGE,
            position_size_usd=POSITION_SIZE_USD,
            status="open",
            exit_price=0.0,
            pnl_usd=0.0,
            pnl_pct=0.0,
            opened_at=time.time(),
            closed_at=0.0,
            strategy=strategy,
        )

        self._open_trades[trade.trade_id] = trade
        # record initial price
        self._signal_prices[symbol] = entry_price

        await self._publish_update(trade)
        log.info(
            "papertrade.opened",
            trade_id=trade.trade_id,
            symbol=symbol,
            side=side,
            entry=entry_price,
            sl=stop_loss,
            tps=take_profits,
        )

    # ------------------------------------------------------------------ price monitor
    async def _price_monitor(self) -> None:
        """Periodically check open trades against latest prices."""
        while self._running:
            try:
                await self._check_trades()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                log.warning("papertrade.monitor.error", error=str(e))
            await asyncio.sleep(PRICE_CHECK_INTERVAL_S)

    async def _check_trades(self) -> None:
        """Check all open trades for TP/SL hits."""
        if not self._open_trades:
            return

        r = get_redis()
        now = time.time()
        to_close: list[PaperTrade] = []

        for trade in list(self._open_trades.values()):
            # get latest price from Redis cache
            cached = await get_json(f"metrics:{trade.symbol}")
            if not cached:
                # try book snapshot
                cached = await get_json(f"book:{trade.symbol}")

            price = None
            if cached:
                if "mid" in cached:
                    price = float(cached["mid"])
                elif "best_bid" in cached and "best_ask" in cached:
                    price = (float(cached["best_bid"]) + float(cached["best_ask"])) / 2.0

            if price is None or price <= 0:
                # timeout check
                if now - trade.opened_at > TRADE_TIMEOUT_S:
                    trade.status = "timeout"
                    trade.exit_price = trade.entry_price
                    trade.pnl_usd = 0.0
                    trade.pnl_pct = 0.0
                    trade.closed_at = now
                    to_close.append(trade)
                continue

            self._signal_prices[trade.symbol] = price

            # check SL / TP
            hit = self._check_tp_sl(trade, price)
            if hit:
                to_close.append(trade)
            elif now - trade.opened_at > TRADE_TIMEOUT_S:
                trade.status = "timeout"
                trade.exit_price = price
                trade.pnl_usd = self._compute_pnl(trade, price)
                trade.pnl_pct = self._compute_pnl_pct(trade, price)
                trade.closed_at = now
                to_close.append(trade)

        for trade in to_close:
            await self._close_trade(trade)

    def _check_tp_sl(self, trade: PaperTrade, price: float) -> bool:
        """Check if price hit TP or SL. Returns True if trade should close."""
        if trade.side == "long":
            # stop loss hit
            if price <= trade.stop_loss:
                trade.status = "loss"
                trade.exit_price = trade.stop_loss
                trade.pnl_usd = self._compute_pnl(trade, trade.stop_loss)
                trade.pnl_pct = self._compute_pnl_pct(trade, trade.stop_loss)
                trade.closed_at = time.time()
                return True
            # take profit hit
            for tp in trade.take_profits:
                if price >= tp:
                    trade.status = "win"
                    trade.exit_price = tp
                    trade.pnl_usd = self._compute_pnl(trade, tp)
                    trade.pnl_pct = self._compute_pnl_pct(trade, tp)
                    trade.closed_at = time.time()
                    return True
        else:  # short
            # stop loss hit
            if price >= trade.stop_loss:
                trade.status = "loss"
                trade.exit_price = trade.stop_loss
                trade.pnl_usd = self._compute_pnl(trade, trade.stop_loss)
                trade.pnl_pct = self._compute_pnl_pct(trade, trade.stop_loss)
                trade.closed_at = time.time()
                return True
            # take profit hit
            for tp in trade.take_profits:
                if price <= tp:
                    trade.status = "win"
                    trade.exit_price = tp
                    trade.pnl_usd = self._compute_pnl(trade, tp)
                    trade.pnl_pct = self._compute_pnl_pct(trade, tp)
                    trade.closed_at = time.time()
                    return True
        return False

    def _compute_pnl(self, trade: PaperTrade, exit_price: float) -> float:
        """Compute P&L in USD."""
        if trade.entry_price <= 0:
            return 0.0
        if trade.side == "long":
            pct = (exit_price - trade.entry_price) / trade.entry_price
        else:
            pct = (trade.entry_price - exit_price) / trade.entry_price
        return round(pct * trade.position_size_usd, 2)

    def _compute_pnl_pct(self, trade: PaperTrade, exit_price: float) -> float:
        """Compute P&L as percentage of margin ($10)."""
        pnl = self._compute_pnl(trade, exit_price)
        return round((pnl / trade.margin_usd) * 100.0, 2)

    # ------------------------------------------------------------------ close trade
    async def _close_trade(self, trade: PaperTrade) -> None:
        """Close a trade, record it, publish update."""
        self._open_trades.pop(trade.trade_id, None)
        self._closed_trades.append(trade)
        # keep only last 500 closed trades
        if len(self._closed_trades) > 500:
            self._closed_trades = self._closed_trades[-500:]

        await self._publish_update(trade)
        await self._save_state()

        log.info(
            "papertrade.closed",
            trade_id=trade.trade_id,
            symbol=trade.symbol,
            status=trade.status,
            pnl=trade.pnl_usd,
            pnl_pct=trade.pnl_pct,
        )

    # ------------------------------------------------------------------ publish
    async def _publish_update(self, trade: PaperTrade) -> None:
        """Publish trade update to Redis."""
        payload = {
            "type": "trade_update",
            "trade": trade.to_dict(),
            "open_count": len(self._open_trades),
            "closed_count": len(self._closed_trades),
            "timestamp": time.time(),
        }
        await publish("papertrade.updates", payload)

    # ------------------------------------------------------------------ state persistence
    async def _save_state(self) -> None:
        """Save closed trades to Redis for persistence across restarts."""
        data = {
            "closed_trades": [t.to_dict() for t in self._closed_trades[-200:]],
            "saved_at": time.time(),
        }
        await set_json("papertrade:state", data, ttl=86400 * 7)  # 7 days

    async def _load_state(self) -> None:
        """Load closed trades from Redis."""
        data = await get_json("papertrade:state")
        if not data:
            return
        closed = data.get("closed_trades", [])
        for t_dict in closed:
            try:
                trade = PaperTrade(
                    trade_id=t_dict["trade_id"],
                    signal_id=t_dict["signal_id"],
                    symbol=t_dict["symbol"],
                    side=t_dict["side"],
                    entry_price=t_dict["entry_price"],
                    stop_loss=t_dict["stop_loss"],
                    take_profits=t_dict["take_profits"],
                    margin_usd=t_dict["margin_usd"],
                    leverage=t_dict["leverage"],
                    position_size_usd=t_dict["position_size_usd"],
                    status=t_dict["status"],
                    exit_price=t_dict["exit_price"],
                    pnl_usd=t_dict["pnl_usd"],
                    pnl_pct=t_dict["pnl_pct"],
                    opened_at=t_dict["opened_at"],
                    closed_at=t_dict["closed_at"],
                    strategy=t_dict.get("strategy", "unknown"),
                )
                self._closed_trades.append(trade)
            except (KeyError, TypeError):
                continue
        log.info("papertrade.state.loaded", closed_count=len(self._closed_trades))

    # ------------------------------------------------------------------ REST helpers
    async def get_results(self) -> dict[str, Any]:
        """Get full paper trading results for REST."""
        now = time.time()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        open_trades = [t.to_dict() for t in self._open_trades.values()]
        closed_today = [
            t for t in self._closed_trades
            if datetime.fromtimestamp(t.closed_at, tz=timezone.utc).strftime("%Y-%m-%d") == today
        ]

        daily = self._compute_daily_stats(closed_today, today)
        all_time = self._compute_daily_stats(self._closed_trades, "all-time")

        # last 7 days breakdown
        daily_history: list[dict] = []
        for i in range(7):
            d = datetime.now(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            from datetime import timedelta
            day = d - timedelta(days=i)
            day_str = day.strftime("%Y-%m-%d")
            day_trades = [
                t for t in self._closed_trades
                if datetime.fromtimestamp(t.closed_at, tz=timezone.utc).strftime("%Y-%m-%d") == day_str
            ]
            if day_trades:
                stats = self._compute_daily_stats(day_trades, day_str)
                daily_history.append(stats.to_dict())

        # open trades P&L (unrealized)
        unrealized_pnl = 0.0
        for trade in self._open_trades.values():
            price = self._signal_prices.get(trade.symbol, trade.entry_price)
            unrealized_pnl += self._compute_pnl(trade, price)

        return {
            "today": daily.to_dict(),
            "all_time": all_time.to_dict(),
            "daily_history": daily_history,
            "open_trades": open_trades,
            "open_count": len(open_trades),
            "unrealized_pnl_usd": round(unrealized_pnl, 2),
            "config": {
                "margin_per_trade": TRADE_MARGIN_USD,
                "leverage": LEVERAGE,
                "position_size": POSITION_SIZE_USD,
            },
            "updated_at": now,
        }

    def _compute_daily_stats(self, trades: list[PaperTrade], label: str) -> DailyStats:
        """Compute aggregated stats for a list of trades."""
        total = len(trades)
        if total == 0:
            return DailyStats(
                date=label,
                total_trades=0,
                wins=0,
                losses=0,
                timeouts=0,
                win_rate=0.0,
                total_pnl_usd=0.0,
                total_pnl_pct=0.0,
                best_trade_usd=0.0,
                worst_trade_usd=0.0,
                avg_trade_usd=0.0,
            )

        wins = sum(1 for t in trades if t.status == "win")
        losses = sum(1 for t in trades if t.status == "loss")
        timeouts = sum(1 for t in trades if t.status == "timeout")
        pnls = [t.pnl_usd for t in trades]
        total_pnl = sum(pnls)
        total_margin = total * TRADE_MARGIN_USD

        return DailyStats(
            date=label,
            total_trades=total,
            wins=wins,
            losses=losses,
            timeouts=timeouts,
            win_rate=round((wins / total) * 100.0, 1) if total > 0 else 0.0,
            total_pnl_usd=round(total_pnl, 2),
            total_pnl_pct=round((total_pnl / total_margin) * 100.0, 1) if total_margin > 0 else 0.0,
            best_trade_usd=round(max(pnls), 2),
            worst_trade_usd=round(min(pnls), 2),
            avg_trade_usd=round(total_pnl / total, 2),
        )

    async def get_recent_trades(self, limit: int = 50) -> list[dict]:
        """Get recent closed trades."""
        recent = self._closed_trades[-limit:]
        recent.reverse()
        return [t.to_dict() for t in recent]


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------
papertrade_engine = PaperTradeEngine()
