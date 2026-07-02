"""Order flow analytics — footprint candles, CVD, delta, absorption.

Subscribes to trades and kline channels. Builds footprint candles (per-price
bid/ask volume), tracks cumulative volume delta, and flags absorption events.

Publishes:
  - footprint.{symbol}  — current footprint candle state
  - cvd.{symbol}        — CVD updates
  - absorption.{symbol} — absorption events (reversal hints)
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass, field

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)

CANDLE_INTERVAL_S = 60  # footprint candle = 1m (aligned to kline)


@dataclass
class FootprintLevel:
    bid_vol: float = 0.0
    ask_vol: float = 0.0

    @property
    def delta(self) -> float:
        return self.ask_vol - self.bid_vol

    @property
    def total(self) -> float:
        return self.bid_vol + self.ask_vol


@dataclass
class FootprintCandle:
    symbol: str
    open_time: int  # ms
    open: float
    high: float
    low: float
    close: float
    levels: dict[float, FootprintLevel] = field(default_factory=dict)
    total_buy: float = 0.0
    total_sell: float = 0.0
    is_closed: bool = False

    @property
    def delta(self) -> float:
        return self.total_buy - self.total_sell

    @property
    def cvd_change(self) -> float:
        return self.delta

    def add_trade(self, price: float, size: float, is_buyer_maker: bool) -> None:
        # aggressor buy -> ask_vol (buyer lifted the ask)
        # aggressor sell -> bid_vol (seller hit the bid)
        lvl = self.levels.setdefault(round(price, 8), FootprintLevel())
        if is_buyer_maker:
            # taker is seller
            lvl.bid_vol += size
            self.total_sell += size
        else:
            # taker is buyer
            lvl.ask_vol += size
            self.total_buy += size
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "open_time": self.open_time,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "total_buy": self.total_buy,
            "total_sell": self.total_sell,
            "delta": self.delta,
            "levels": [
                {"price": p, "bid": lv.bid_vol, "ask": lv.ask_vol, "delta": lv.delta, "total": lv.total}
                for p, lv in sorted(self.levels.items())
            ],
            "is_closed": self.is_closed,
        }


class OrderFlowAnalytics(BaseAnalytics):
    """Tracks footprint candles + CVD + absorption per symbol."""

    name = "orderflow"
    subscribe_patterns = ["md.*.trades", "md.*.kline"]

    def __init__(self) -> None:
        super().__init__()
        # symbol -> current candle
        self.candles: dict[str, FootprintCandle] = {}
        # symbol -> cumulative delta
        self.cvd: dict[str, float] = defaultdict(float)
        # symbol -> list of recent closed candles (for divergence detection)
        self.history: dict[str, list[FootprintCandle]] = defaultdict(list)
        self._publish_task: asyncio.Task | None = None

    async def start(self) -> None:
        await super().start()
        self._publish_task = asyncio.create_task(self._periodic_publish())

    async def stop(self) -> None:
        if self._publish_task:
            self._publish_task.cancel()
            await asyncio.gather(self._publish_task, return_exceptions=True)
        await super().stop()

    # ------------------------------------------------------- handle events
    async def handle(self, channel: str, payload: dict) -> None:
        if channel.endswith(".trades"):
            await self._on_trade(payload)
        elif channel.endswith(".kline"):
            await self._on_kline(payload)

    async def _on_trade(self, payload: dict) -> None:
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        price = payload.get("price", 0)
        size = payload.get("size", 0)
        # MarketDataEngine sends is_buyer_maker; ScreenerEngine sends
        # side "buy"/"sell" (sell = buyer is maker).
        is_maker = payload.get("is_buyer_maker")
        if is_maker is None:
            is_maker = payload.get("side") == "sell"
        ts = payload.get("ts", 0)

        candle = self._get_or_create_candle(symbol, price, ts)
        candle.add_trade(price, size, is_maker)

        # update CVD
        delta = -size if is_maker else size
        self.cvd[symbol] += delta

    async def _on_kline(self, payload: dict) -> None:
        """When a kline closes, close the footprint candle and check absorption."""
        symbol = payload.get("symbol", "")
        if not symbol or not payload.get("closed", False):
            return
        candle = self.candles.get(symbol)
        if candle and not candle.is_closed:
            candle.is_closed = True
            self.history[symbol].append(candle)
            if len(self.history[symbol]) > 100:
                self.history[symbol].pop(0)
            # check for absorption in this candle
            await self._check_absorption(symbol, candle)
            # publish closed footprint
            await self.emit(f"footprint.{symbol}", candle.to_dict())
            # remove current candle so next trade creates a new one
            self.candles.pop(symbol, None)

    def _get_or_create_candle(self, symbol: str, price: float, ts_ms: int) -> FootprintCandle:
        candle = self.candles.get(symbol)
        if candle is None:
            # align to minute boundary
            open_time = (ts_ms // (CANDLE_INTERVAL_S * 1000)) * (CANDLE_INTERVAL_S * 1000)
            candle = FootprintCandle(
                symbol=symbol,
                open_time=open_time,
                open=price,
                high=price,
                low=price,
                close=price,
            )
            self.candles[symbol] = candle
        return candle

    # ------------------------------------------------------- absorption
    async def _check_absorption(self, symbol: str, candle: FootprintCandle) -> None:
        """Detect absorption: large volume at a level where delta flips vs candle delta."""
        if not candle.levels:
            return
        totals = [lv.total for lv in candle.levels.values()]
        if not totals:
            return
        totals_sorted = sorted(totals, reverse=True)
        # top decile threshold
        threshold = totals_sorted[min(9, len(totals_sorted) - 1)] if len(totals_sorted) >= 10 else totals_sorted[0]
        candle_delta = candle.delta
        for price, lv in candle.levels.items():
            if lv.total < threshold:
                continue
            # delta flip: level delta opposite sign to candle delta
            if (candle_delta > 0 and lv.delta < 0) or (candle_delta < 0 and lv.delta > 0):
                event = {
                    "symbol": symbol,
                    "price": price,
                    "level_bid": lv.bid_vol,
                    "level_ask": lv.ask_vol,
                    "level_delta": lv.delta,
                    "candle_delta": candle_delta,
                    "open_time": candle.open_time,
                    "ts": int(time.time() * 1000),
                    "type": "absorption",
                }
                log.info("analytics.absorption", symbol=symbol, price=price, delta=lv.delta)
                await self.emit(f"absorption.{symbol}", event)

    # ------------------------------------------------------- periodic publish
    async def _periodic_publish(self) -> None:
        """Publish live footprint + CVD state every second."""
        while self._running:
            await asyncio.sleep(1.0)
            for symbol, candle in list(self.candles.items()):
                await self.emit(f"footprint.{symbol}", candle.to_dict())
                await self.emit(f"cvd.{symbol}", {
                    "symbol": symbol,
                    "cvd": self.cvd[symbol],
                    "candle_delta": candle.delta,
                    "ts": int(time.time() * 1000),
                })

    # ------------------------------------------------------- read accessors
    def get_cvd(self, symbol: str) -> float:
        return self.cvd.get(symbol, 0.0)

    def get_current_candle(self, symbol: str) -> FootprintCandle | None:
        return self.candles.get(symbol)

    def get_history(self, symbol: str, n: int = 50) -> list[FootprintCandle]:
        return self.history.get(symbol, [])[-n:]
