"""Premium feed connector for Gold (XAUUSD) and Forex pairs.

Unlike crypto exchanges, gold/forex data providers typically use REST APIs
with polling (not WebSocket). This connector polls the configured provider
at a configurable interval and emits NormalizedTrade + NormalizedKline events
so the rest of the pipeline (analytics, signals) works identically to crypto.

Supported providers:
  - polygon:     Polygon.io (real-time forex + aggregates)
  - alphavantage: Alpha Vantage (Global Quote + TIME_SERIES_INTRADAY)
  - twelvedata:  Twelve Data (price + time_series)

The connector is gated behind the Elite tier (premium feed).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.config import settings
from app.connectors.models import (
    ExchangeName,
    NormalizedKline,
    NormalizedTrade,
    Side,
)
from app.utils.logging import get_logger
from app.utils.redis import publish

log = get_logger(__name__)

# Kline interval in ms (1 minute)
KLINE_INTERVAL_MS = 60_000


class PremiumFeedConnector:
    """REST-polling connector for gold/forex premium data."""

    name: ExchangeName = "polygon"

    def __init__(self) -> None:
        self.provider: str = settings.premium_feed_provider
        self.api_key: str = settings.premium_feed_api_key
        self.poll_interval: int = settings.premium_feed_poll_interval_s
        self.symbols: list[str] = list(settings.premium_symbols)
        self._running = False
        self._task: asyncio.Task | None = None
        self._session = None
        # track last price per symbol for trade generation
        self._last_price: dict[str, float] = {}
        # track kline state per symbol
        self._klines: dict[str, dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.provider and self.api_key and self.symbols)

    async def start(self, symbols: list[str] | None = None) -> None:
        if not self.enabled:
            log.warning(
                "premium_feed.disabled",
                reason="missing provider, api_key, or symbols",
            )
            return
        if symbols:
            self.symbols = symbols
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())
        log.info(
            "premium_feed.started",
            provider=self.provider,
            symbols=self.symbols,
            interval_s=self.poll_interval,
        )

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._session and not self._session.closed:
            await self._session.close()
        log.info("premium_feed.stopped")

    async def _get_session(self):
        if self._session is None or self._session.closed:
            from app.proxy.router import proxy_router

            self._session = await proxy_router.aiohttp_session()
        return self._session

    async def _poll_loop(self) -> None:
        """Main polling loop — fetches latest prices and emits events."""
        try:
            while self._running:
                for symbol in self.symbols:
                    try:
                        await self._poll_symbol(symbol)
                    except Exception as e:  # noqa: BLE001
                        log.error("premium_feed.poll.error", symbol=symbol, error=str(e))
                await asyncio.sleep(self.poll_interval)
        except asyncio.CancelledError:
            pass

    async def _poll_symbol(self, symbol: str) -> None:
        """Fetch the latest price for a symbol and emit trade + kline events."""
        price = await self._fetch_price(symbol)
        if price is None or price <= 0:
            return

        now_ms = int(time.time() * 1000)
        prev = self._last_price.get(symbol)

        # Emit a trade event (synthetic — represents the latest tick)
        side = Side.BUY if prev is None or price >= prev else Side.SELL
        trade = NormalizedTrade(
            exchange=self.provider,
            symbol=symbol,
            trade_id=f"{symbol}-{now_ms}",
            price=price,
            size=0.0,  # forex doesn't have volume per tick
            ts_ms=now_ms,
            side=side,
            is_buyer_maker=(side == Side.SELL),
        )
        await publish(f"md.{symbol}.trades", trade.to_dict())

        # Update / emit kline
        await self._update_kline(symbol, price, now_ms)

        self._last_price[symbol] = price

    async def _update_kline(self, symbol: str, price: float, now_ms: int) -> None:
        """Build 1-minute klines from polled prices."""
        kline_start = (now_ms // KLINE_INTERVAL_MS) * KLINE_INTERVAL_MS
        kline = self._klines.get(symbol)

        if kline is None or kline["open_time_ms"] != kline_start:
            # close previous kline if exists
            if kline is not None:
                closed = NormalizedKline(
                    exchange=self.provider,
                    symbol=symbol,
                    interval="1m",
                    open_time_ms=kline["open_time_ms"],
                    close_time_ms=kline_start - 1,
                    open=kline["open"],
                    high=kline["high"],
                    low=kline["low"],
                    close=kline["close"],
                    volume=0.0,
                    is_closed=True,
                )
                await publish(f"md.{symbol}.kline", closed.to_dict())
            # start new kline
            self._klines[symbol] = {
                "open_time_ms": kline_start,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
            }
        else:
            kline["high"] = max(kline["high"], price)
            kline["low"] = min(kline["low"], price)
            kline["close"] = price

        # emit in-progress kline
        kl = self._klines[symbol]
        in_progress = NormalizedKline(
            exchange=self.provider,
            symbol=symbol,
            interval="1m",
            open_time_ms=kl["open_time_ms"],
            close_time_ms=kl["open_time_ms"] + KLINE_INTERVAL_MS - 1,
            open=kl["open"],
            high=kl["high"],
            low=kl["low"],
            close=kl["close"],
            volume=0.0,
            is_closed=False,
        )
        await publish(f"md.{symbol}.kline", in_progress.to_dict())

    async def _fetch_price(self, symbol: str) -> float | None:
        """Fetch the latest price from the configured provider."""
        if self.provider == "polygon":
            return await self._fetch_polygon(symbol)
        elif self.provider == "alphavantage":
            return await self._fetch_alphavantage(symbol)
        elif self.provider == "twelvedata":
            return await _fetch_twelvedata(self, symbol)
        else:
            log.warning("premium_feed.unknown_provider", provider=self.provider)
            return None

    async def _fetch_polygon(self, symbol: str) -> float | None:
        """Polygon.io forex/ticker price endpoint."""
        import aiohttp

        # Polygon uses different symbol format: XAUUSD -> C:XAUUSD
        ticker = f"C:{symbol}"
        url = f"https://api.polygon.io/v2/last/forex/{ticker}"
        params = {"apiKey": self.api_key}
        try:
            session = await self._get_session()
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    log.debug("polygon.fetch.failed", symbol=symbol, status=resp.status)
                    return None
                data = await resp.json()
                return data.get("last", {}).get("price")
        except Exception as e:  # noqa: BLE001
            log.debug("polygon.fetch.error", symbol=symbol, error=str(e))
            return None

    async def _fetch_alphavantage(self, symbol: str) -> float | None:
        """Alpha Vantage CURRENCY_EXCHANGE_RATE endpoint."""
        import aiohttp

        # Alpha Vantage: split symbol into from/to (XAUUSD -> XAU/USD)
        if len(symbol) == 6:
            from_ccy, to_ccy = symbol[:3], symbol[3:]
        else:
            from_ccy, to_ccy = symbol, "USD"
        url = "https://www.alphavantage.co/query"
        params = {
            "function": "CURRENCY_EXCHANGE_RATE",
            "from_currency": from_ccy,
            "to_currency": to_ccy,
            "apikey": self.api_key,
        }
        try:
            session = await self._get_session()
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                rate = data.get("Realtime Currency Exchange Rate", {})
                return float(rate.get("5. Exchange Rate", 0)) or None
        except Exception as e:  # noqa: BLE001
            log.debug("alphavantage.fetch.error", symbol=symbol, error=str(e))
            return None


async def _fetch_twelvedata(connector: PremiumFeedConnector, symbol: str) -> float | None:
    """Twelve Data price endpoint."""
    import aiohttp

    url = "https://api.twelvedata.com/price"
    params = {"symbol": symbol, "apikey": connector.api_key}
    try:
        session = await connector._get_session()
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            price = data.get("price")
            return float(price) if price else None
    except Exception as e:  # noqa: BLE001
        log.debug("twelvedata.fetch.error", symbol=symbol, error=str(e))
        return None


# Singleton
premium_feed = PremiumFeedConnector()
