"""Volume Profile (VPVR) — POC, VAH, VAL.

Builds a price-volume histogram over a visible range of trades, finds the
Point of Control (highest volume price), and the Value Area (70% of volume).

Subscribes to trades channel. Publishes volumeprofile.{symbol} periodically.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass, field

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)

VALUE_AREA_PCT = 0.70
MAX_TRADES = 5000  # rolling window of trades per symbol


@dataclass
class VolumeProfile:
    symbol: str
    rows: dict[float, float] = field(default_factory=dict)  # price -> volume
    poc: float | None = None
    vah: float | None = None
    val: float | None = None
    total_volume: float = 0.0
    ts: int = 0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "poc": self.poc,
            "vah": self.vah,
            "val": self.val,
            "total_volume": self.total_volume,
            "rows": [{"price": p, "volume": v} for p, v in sorted(self.rows.items())],
            "ts": self.ts,
        }


class VolumeProfileAnalytics(BaseAnalytics):
    """Computes volume profile from a rolling window of trades."""

    name = "volumeprofile"
    subscribe_patterns = ["md.*.trades"]

    bin_count = 100  # max price bins

    def __init__(self) -> None:
        super().__init__()
        # symbol -> list of (price, size)
        self.trades: dict[str, list[tuple[float, float]]] = {}
        self.profiles: dict[str, VolumeProfile] = {}
        self._publish_task: asyncio.Task | None = None

    async def start(self) -> None:
        await super().start()
        self._publish_task = asyncio.create_task(self._periodic_publish())

    async def stop(self) -> None:
        if self._publish_task:
            self._publish_task.cancel()
            await asyncio.gather(self._publish_task, return_exceptions=True)
        await super().stop()

    async def handle(self, channel: str, payload: dict) -> None:
        if not channel.endswith(".trades"):
            return
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        price = payload.get("price", 0)
        size = payload.get("size", 0)
        if price <= 0 or size <= 0:
            return
        trades = self.trades.setdefault(symbol, [])
        trades.append((price, size))
        if len(trades) > MAX_TRADES:
            # drop oldest 20%
            del trades[: len(trades) // 5]

    async def _periodic_publish(self) -> None:
        """Recompute and publish volume profiles every 5 seconds."""
        while self._running:
            await asyncio.sleep(5.0)
            for symbol, trades in list(self.trades.items()):
                if not trades:
                    continue
                profile = self._compute(symbol, trades)
                self.profiles[symbol] = profile
                await self.emit(f"volumeprofile.{symbol}", profile.to_dict())

    def _compute(self, symbol: str, trades: list[tuple[float, float]]) -> VolumeProfile:
        prices = [t[0] for t in trades]
        pmin, pmax = min(prices), max(prices)
        if pmax <= pmin:
            return VolumeProfile(symbol=symbol, ts=int(time.time() * 1000))
        bin_size = max((pmax - pmin) / self.bin_count, 1e-12)
        rows: dict[float, float] = defaultdict(float)
        for price, size in trades:
            binned = round(round(price / bin_size) * bin_size, 8)
            rows[binned] += size
        total = sum(rows.values())
        poc = max(rows, key=rows.get) if rows else None
        vah, val = self._value_area(rows, poc, total)
        return VolumeProfile(
            symbol=symbol,
            rows=dict(rows),
            poc=poc,
            vah=vah,
            val=val,
            total_volume=total,
            ts=int(time.time() * 1000),
        )

    def _value_area(self, rows: dict[float, float], poc: float | None, total: float) -> tuple[float | None, float | None]:
        """Expand outward from POC until VALUE_AREA_PCT of volume captured."""
        if not poc or total <= 0:
            return None, None
        sorted_prices = sorted(rows.keys())
        poc_idx = sorted_prices.index(poc) if poc in sorted_prices else len(sorted_prices) // 2
        target = total * VALUE_AREA_PCT
        captured = rows[poc]
        lo, hi = poc_idx, poc_idx
        while captured < target and (lo > 0 or hi < len(sorted_prices) - 1):
            # expand to whichever side has more volume
            below = rows[sorted_prices[lo - 1]] if lo > 0 else -1
            above = rows[sorted_prices[hi + 1]] if hi < len(sorted_prices) - 1 else -1
            if above >= below and hi < len(sorted_prices) - 1:
                hi += 1
                captured += above
            elif lo > 0:
                lo -= 1
                captured += below
            else:
                break
        return sorted_prices[hi], sorted_prices[lo]

    # ------------------------------------------------------- read accessors
    def get_profile(self, symbol: str) -> VolumeProfile | None:
        return self.profiles.get(symbol)
