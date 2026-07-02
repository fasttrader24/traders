"""Liquidity zones & sweep detection.

Detects equal highs/lows (BSL/SSL — where stops cluster) and flags sweeps
(price wicks beyond a level then reclaims it = reversal trigger).

Subscribes to kline channel. Publishes liquidity.{symbol} and sweep.{symbol}.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)


@dataclass
class LiquidityZone:
    symbol: str
    side: str  # "bsl" (buy-side, above) | "ssl" (sell-side, below)
    price: float
    touches: int  # how many pivots formed this level
    swept: bool = False
    swept_at: int | None = None

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "price": self.price,
            "touches": self.touches,
            "swept": self.swept,
            "swept_at": self.swept_at,
        }


@dataclass
class SweepEvent:
    symbol: str
    side: str  # "bsl_sweep" | "ssl_sweep"
    level: float
    reclaim_price: float
    ts: int

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "level": self.level,
            "reclaim_price": self.reclaim_price,
            "ts": self.ts,
        }


def _pivot_highs(klines: list[dict], left: int = 5, right: int = 5) -> list[tuple[int, float]]:
    """Return [(index, price)] of pivot highs."""
    pivots: list[tuple[int, float]] = []
    for i in range(left, len(klines) - right):
        ph = klines[i]["h"]
        is_pivot = all(klines[i]["h"] >= klines[j]["h"] for j in range(i - left, i + right + 1) if j != i)
        if is_pivot:
            pivots.append((i, ph))
    return pivots


def _pivot_lows(klines: list[dict], left: int = 5, right: int = 5) -> list[tuple[int, float]]:
    """Return [(index, price)] of pivot lows."""
    pivots: list[tuple[int, float]] = []
    for i in range(left, len(klines) - right):
        pl = klines[i]["l"]
        is_pivot = all(klines[i]["l"] <= klines[j]["l"] for j in range(i - left, i + right + 1) if j != i)
        if is_pivot:
            pivots.append((i, pl))
    return pivots


def _cluster(prices: list[float], tolerance_pct: float) -> list[LiquidityZone]:
    """Cluster pivot prices within tolerance into liquidity zones."""
    if not prices:
        return []
    # Filter out zero/negative prices — they are invalid and cause
    # division-by-zero when computing percentage tolerance.
    prices_sorted = sorted(p for p in prices if p > 0)
    if not prices_sorted:
        return []
    zones: list[LiquidityZone] = []
    current = [prices_sorted[0]]
    for p in prices_sorted[1:]:
        ref = current[-1]
        if ref > 0 and abs(p - ref) / ref * 100 <= tolerance_pct:
            current.append(p)
        else:
            avg = sum(current) / len(current)
            zones.append(LiquidityZone(symbol="", side="", price=avg, touches=len(current)))
            current = [p]
    avg = sum(current) / len(current)
    zones.append(LiquidityZone(symbol="", side="", price=avg, touches=len(current)))
    return zones


class LiquidityAnalytics(BaseAnalytics):
    """Detects liquidity zones and sweeps."""

    name = "liquidity"
    subscribe_patterns = ["md.*.kline"]

    tolerance_pct = 0.05  # 0.05% clustering tolerance
    pivot_left = 5
    pivot_right = 5

    def __init__(self) -> None:
        super().__init__()
        self.klines: dict[str, list[dict]] = {}
        self.zones: dict[str, list[LiquidityZone]] = {}

    async def handle(self, channel: str, payload: dict) -> None:
        if not channel.endswith(".kline"):
            return
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        kl = self.klines.setdefault(symbol, [])
        # Support both short (o/h/l/c from MarketDataEngine) and full
        # (open/high/low/close from ScreenerEngine) field name formats.
        entry = {
            "o": payload.get("o", payload.get("open", 0)),
            "h": payload.get("h", payload.get("high", 0)),
            "l": payload.get("l", payload.get("low", 0)),
            "c": payload.get("c", payload.get("close", 0)),
            "ts": payload.get("open_time", payload.get("ts", 0)),
            "closed": payload.get("closed", payload.get("is_closed", False)),
        }
        if kl and kl[-1]["ts"] == entry["ts"]:
            kl[-1] = entry
        else:
            kl.append(entry)
            if len(kl) > 200:
                kl.pop(0)
        if not entry["closed"]:
            return
        await self._detect_zones(symbol)
        await self._check_sweeps(symbol)

    async def _detect_zones(self, symbol: str) -> None:
        kl = self.klines.get(symbol, [])
        if len(kl) < self.pivot_left + self.pivot_right + 1:
            return
        ph = _pivot_highs(kl, self.pivot_left, self.pivot_right)
        pl = _pivot_lows(kl, self.pivot_left, self.pivot_right)
        bsl = _cluster([p for _, p in ph], self.tolerance_pct)
        ssl = _cluster([p for _, p in pl], self.tolerance_pct)
        for z in bsl:
            z.symbol = symbol
            z.side = "bsl"
        for z in ssl:
            z.symbol = symbol
            z.side = "ssl"
        # preserve swept status from previous detection
        old = {z.price: z.swept for z in self.zones.get(symbol, [])}
        merged = bsl + ssl
        for z in merged:
            # match by approximate price
            for old_price, swept in old.items():
                if old_price > 0 and abs(z.price - old_price) / old_price * 100 <= self.tolerance_pct:
                    z.swept = swept
                    break
        self.zones[symbol] = merged
        await self._publish(symbol)

    async def _check_sweeps(self, symbol: str) -> None:
        kl = self.klines.get(symbol, [])
        if len(kl) < 2:
            return
        candle = kl[-1]
        c_high, c_low, c_close = candle["h"], candle["l"], candle["c"]
        zones = self.zones.get(symbol, [])
        for z in zones:
            if z.swept:
                continue
            if z.side == "bsl":
                # wick above level but body closes below = sweep
                if c_high > z.price and c_close < z.price:
                    z.swept = True
                    z.swept_at = int(time.time() * 1000)
                    event = SweepEvent(
                        symbol=symbol, side="bsl_sweep", level=z.price,
                        reclaim_price=c_close, ts=z.swept_at,
                    )
                    log.info("analytics.sweep.bsl", symbol=symbol, level=z.price)
                    await self.emit(f"sweep.{symbol}", event.to_dict())
            else:  # ssl
                if c_low < z.price and c_close > z.price:
                    z.swept = True
                    z.swept_at = int(time.time() * 1000)
                    event = SweepEvent(
                        symbol=symbol, side="ssl_sweep", level=z.price,
                        reclaim_price=c_close, ts=z.swept_at,
                    )
                    log.info("analytics.sweep.ssl", symbol=symbol, level=z.price)
                    await self.emit(f"sweep.{symbol}", event.to_dict())
        await self._publish(symbol)

    async def _publish(self, symbol: str) -> None:
        zones = self.zones.get(symbol, [])
        payload = {
            "symbol": symbol,
            "zones": [z.to_dict() for z in zones],
            "ts": int(time.time() * 1000),
        }
        await self.emit(f"liquidity.{symbol}", payload)

    # ------------------------------------------------------- read accessors
    def get_zones(self, symbol: str, unswept_only: bool = False) -> list[LiquidityZone]:
        zones = self.zones.get(symbol, [])
        if unswept_only:
            return [z for z in zones if not z.swept]
        return zones
