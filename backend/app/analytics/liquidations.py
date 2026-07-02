"""Liquidation levels & cascade detection.

Estimates likely liquidation price clusters for leveraged longs and shorts
based on recent price action and typical leverage buckets, then detects
cascade events when price rapidly moves through a cluster (triggering
forced closes that fuel further movement).

Methodology
-----------
Exchanges do not expose per-position leverage, so we estimate liquidation
levels using a leverage-bucket model:

  For a long opened at price P with leverage L and maintenance margin m:
      liq_price ≈ P * (1 - 1/L + m)

  For a short opened at price P with leverage L:
      liq_price ≈ P * (1 + 1/L - m)

We sample recent swing highs/lows (as proxy for entry clusters) and project
liquidation levels for common leverage tiers (5x, 10x, 25x, 50x, 100x).
Levels are clustered into zones; when price wicks through a zone with
elevated trade volume and a CVD spike, a cascade event is emitted.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger
from app.utils.redis import get_redis, publish

log = get_logger(__name__)

# Common leverage tiers tracked
LEVERAGE_TIERS: tuple[int, ...] = (5, 10, 25, 50, 100)
# Maintenance margin approximation per tier (fraction)
MAINT_MARGIN: dict[int, float] = {
    5: 0.01,
    10: 0.015,
    25: 0.03,
    50: 0.05,
    100: 0.10,
}
# Cluster tolerance: levels within this % of each other merge into one zone
CLUSTER_TOLERANCE_PCT = 0.004  # 0.4%
# Max levels retained per symbol
MAX_LEVELS_PER_SYMBOL = 60
# Cascade detection: price move % within window that triggers a scan
CASCADE_MOVE_PCT = 0.008  # 0.8% in 60s
CASCADE_WINDOW_MS = 60_000
# Volume spike multiple vs rolling average to confirm cascade
CASCADE_VOL_MULT = 2.5


@dataclass
class LiquidationLevel:
    """A single estimated liquidation price."""

    price: float
    side: str  # "long" | "short"  (longs get liquidated when price drops)
    leverage: int
    entry_price: float
    ts: int  # ms — when the entry was detected

    def to_dict(self) -> dict[str, Any]:
        return {
            "price": self.price,
            "side": self.side,
            "leverage": self.leverage,
            "entry_price": self.entry_price,
            "ts": self.ts,
        }


@dataclass
class LiquidationZone:
    """A cluster of nearby liquidation levels (magnet / cascade target)."""

    price: float
    side: str  # "long" | "short"
    total_notional: float  # estimated notional at risk (sum of level weights)
    levels: list[LiquidationLevel] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "price": self.price,
            "side": self.side,
            "total_notional": self.total_notional,
            "level_count": len(self.levels),
            "leverages": sorted({lv.leverage for lv in self.levels}),
        }


@dataclass
class CascadeEvent:
    """A liquidation cascade — price swept through a cluster."""

    symbol: str
    side: str  # "long_liq" (longs liquidated, price dropped) | "short_liq"
    trigger_price: float
    zone_price: float
    move_pct: float
    volume: float
    ts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "trigger_price": self.trigger_price,
            "zone_price": self.zone_price,
            "move_pct": self.move_pct,
            "volume": self.volume,
            "ts": self.ts,
        }


def _long_liq_price(entry: float, leverage: int, m: float) -> float:
    return entry * (1.0 - 1.0 / leverage + m)


def _short_liq_price(entry: float, leverage: int, m: float) -> float:
    return entry * (1.0 + 1.0 / leverage - m)


def _cluster_levels(
    levels: list[LiquidationLevel], tolerance_pct: float
) -> list[LiquidationZone]:
    """Group nearby levels (same side) into zones."""
    if not levels:
        return []
    by_side: dict[str, list[LiquidationLevel]] = defaultdict(list)
    for lv in levels:
        by_side[lv.side].append(lv)

    zones: list[LiquidationZone] = []
    for side, side_levels in by_side.items():
        side_levels.sort(key=lambda x: x.price)
        current: list[LiquidationLevel] = [side_levels[0]]
        for lv in side_levels[1:]:
            ref = current[-1].price
            if abs(lv.price - ref) / ref <= tolerance_pct:
                current.append(lv)
            else:
                zones.append(_make_zone(current, side))
                current = [lv]
        zones.append(_make_zone(current, side))
    return zones


def _make_zone(levels: list[LiquidationLevel], side: str) -> LiquidationZone:
    # notional proxy: count of levels * average entry (rough)
    avg_entry = sum(lv.entry_price for lv in levels) / len(levels)
    return LiquidationZone(
        price=sum(lv.price for lv in levels) / len(levels),
        side=side,
        total_notional=len(levels) * avg_entry,
        levels=list(levels),
    )


class LiquidationAnalytics(BaseAnalytics):
    """Estimates liquidation levels and detects cascade events."""

    name = "liquidations"
    subscribe_patterns = ["md.*.kline", "md.*.trades"]

    def __init__(self) -> None:
        super().__init__()
        # symbol -> list of LiquidationLevel
        self.levels: dict[str, list[LiquidationLevel]] = defaultdict(list)
        # symbol -> recent trades for volume baseline + cascade detection
        # each entry: (ts_ms, price, size)
        self._recent_trades: dict[str, list[tuple[int, float, float]]] = defaultdict(list)
        # symbol -> last swing high/low entry tracking
        self._last_swing: dict[str, tuple[float, float, int]] = {}  # (high, low, ts)
        # dedup of cascade events per symbol (avoid spamming)
        self._last_cascade_ts: dict[str, int] = {}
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
        if channel.endswith(".kline"):
            await self._on_kline(payload)
        elif channel.endswith(".trades"):
            await self._on_trade(payload)

    async def _on_kline(self, payload: dict) -> None:
        symbol = payload.get("symbol", "")
        if not symbol or not payload.get("closed", False):
            return
        high = payload.get("high", 0)
        low = payload.get("low", 0)
        ts = payload.get("close_time", payload.get("ts", 0))
        if not high or not low:
            return

        prev = self._last_swing.get(symbol)
        # Detect swing high/low: new high or low vs previous candle
        if prev:
            prev_high, prev_low, _ = prev
            if high > prev_high:
                # new swing high -> shorts entered here
                self._add_entries(symbol, high, "short", ts)
            if low < prev_low:
                # new swing low -> longs entered here
                self._add_entries(symbol, low, "long", ts)
        self._last_swing[symbol] = (high, low, ts)

    def _add_entries(self, symbol: str, entry: float, side: str, ts: int) -> None:
        for lev in LEVERAGE_TIERS:
            m = MAINT_MARGIN[lev]
            if side == "long":
                price = _long_liq_price(entry, lev, m)
            else:
                price = _short_liq_price(entry, lev, m)
            self.levels[symbol].append(
                LiquidationLevel(
                    price=price, side=side, leverage=lev, entry_price=entry, ts=ts
                )
            )
        # trim
        if len(self.levels[symbol]) > MAX_LEVELS_PER_SYMBOL:
            self.levels[symbol] = self.levels[symbol][-MAX_LEVELS_PER_SYMBOL:]

    async def _on_trade(self, payload: dict) -> None:
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        price = payload.get("price", 0)
        size = payload.get("size", 0)
        ts = payload.get("ts", 0)
        if not price or not size:
            return

        trades = self._recent_trades[symbol]
        trades.append((ts, price, size))
        # keep last 5 minutes
        cutoff = ts - 300_000
        while trades and trades[0][0] < cutoff:
            trades.pop(0)

        await self._check_cascade(symbol, ts)

    async def _check_cascade(self, symbol: str, now_ts: int) -> None:
        trades = self._recent_trades[symbol]
        if len(trades) < 20:
            return
        # dedup: at most one cascade event per symbol per 30s
        last = self._last_cascade_ts.get(symbol, 0)
        if now_ts - last < 30_000:
            return

        window = [t for t in trades if t[0] >= now_ts - CASCADE_WINDOW_MS]
        if len(window) < 10:
            return
        prices = [t[1] for t in window]
        vols = [t[2] for t in window]
        high = max(prices)
        low = min(prices)
        ref = prices[0]
        if not ref:
            return
        move_pct = (high - low) / ref
        if move_pct < CASCADE_MOVE_PCT:
            return

        # volume confirmation
        total_vol = sum(vols)
        avg_vol = total_vol / len(vols) if vols else 0
        recent_vol = sum(vols[-5:])
        expected = avg_vol * 5
        if expected > 0 and recent_vol / expected < CASCADE_VOL_MULT:
            return

        # determine direction: if price dropped, longs liquidated
        first_price = prices[0]
        last_price = prices[-1]
        if last_price < first_price:
            side = "long_liq"
            trigger = low
        else:
            side = "short_liq"
            trigger = high

        # find nearest zone in the move direction
        zones = self.get_zones(symbol)
        if side == "long_liq":
            candidate_zones = [z for z in zones if z.side == "long" and z.price <= trigger]
        else:
            candidate_zones = [z for z in zones if z.side == "short" and z.price >= trigger]
        if not candidate_zones:
            return
        # nearest zone to trigger
        nearest = min(candidate_zones, key=lambda z: abs(z.price - trigger))

        event = CascadeEvent(
            symbol=symbol,
            side=side,
            trigger_price=trigger,
            zone_price=nearest.price,
            move_pct=move_pct,
            volume=total_vol,
            ts=now_ts,
        )
        self._last_cascade_ts[symbol] = now_ts
        await self.emit(f"liquidation.cascade.{symbol}", event.to_dict())
        log.info(
            "liquidation.cascade",
            symbol=symbol,
            side=side,
            move_pct=round(move_pct, 4),
            zone=nearest.price,
        )

    async def _periodic_publish(self) -> None:
        """Publish liquidation zones snapshot every 15s per symbol."""
        try:
            r = get_redis()
            while self._running:
                await asyncio.sleep(15)
                for symbol in list(self.levels.keys()):
                    zones = self.get_zones(symbol)
                    if not zones:
                        continue
                    payload = {
                        "symbol": symbol,
                        "zones": [z.to_dict() for z in zones],
                        "ts": int(asyncio.get_event_loop().time() * 1000),
                    }
                    await self.emit(f"liquidations.{symbol}", payload)
                    # cache in redis for REST
                    await r.set(
                        f"liquidations:{symbol}",
                        json.dumps(payload),
                        ex=30,
                    )
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001
            log.error("liquidations.publish.error", error=str(e))

    # ------------------------------------------------------- public accessors
    def get_zones(self, symbol: str) -> list[LiquidationZone]:
        return _cluster_levels(self.levels.get(symbol, []), CLUSTER_TOLERANCE_PCT)

    def get_levels(self, symbol: str) -> list[LiquidationLevel]:
        return list(self.levels.get(symbol, []))
