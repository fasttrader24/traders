"""Order Blocks (SMC) detection + mitigation tracking.

An order block is the last opposite-color candle before a strong impulsive
(displacement) move. When price returns to an unmitigated OB zone with
order-flow confirmation, it predicts a reversal.

Subscribes to kline channel. Publishes orderblocks.{symbol} on detection
and mitigation changes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)


@dataclass
class OrderBlock:
    symbol: str
    ob_type: str  # "bullish_ob" | "bearish_ob"
    high: float
    low: float
    formed_at: int  # ms
    strength: float  # displacement body / ATR
    mitigated: bool = False
    mitigated_at: int | None = None
    price_at_mitigation: float | None = None

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "ob_type": self.ob_type,
            "high": self.high,
            "low": self.low,
            "formed_at": self.formed_at,
            "strength": self.strength,
            "mitigated": self.mitigated,
            "mitigated_at": self.mitigated_at,
            "price_at_mitigation": self.price_at_mitigation,
        }


def _atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float:
    """Simple ATR over the last `period` candles."""
    if len(closes) < 2:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    period = min(period, len(trs))
    if period == 0:
        return 0.0
    return sum(trs[-period:]) / period


class OrderBlockAnalytics(BaseAnalytics):
    """Detects order blocks from closed klines and tracks mitigation."""

    name = "orderblocks"
    subscribe_patterns = ["md.*.kline"]

    # config
    displacement_atr_mult = 1.5
    displacement_body_ratio = 0.6
    lookback_candles = 6  # how far back to search for the opposite candle
    max_obs_per_symbol = 50

    def __init__(self) -> None:
        super().__init__()
        # symbol -> list of recent klines [{o,h,l,c,ts}]
        self.klines: dict[str, list[dict]] = {}
        # symbol -> list of OrderBlock
        self.order_blocks: dict[str, list[OrderBlock]] = {}

    async def handle(self, channel: str, payload: dict) -> None:
        if not channel.endswith(".kline"):
            return
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        # accumulate klines (update last if same open_time, else append)
        # Support both short (o/h/l/c from MarketDataEngine) and full
        # (open/high/low/close from ScreenerEngine) field name formats.
        kl = self.klines.setdefault(symbol, [])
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

        # only run detection on closed candles
        if not entry["closed"]:
            return
        await self._detect(symbol)
        await self._check_mitigation(symbol)

    async def _detect(self, symbol: str) -> None:
        kl = self.klines.get(symbol, [])
        if len(kl) < 3:
            return
        i = len(kl) - 1
        candle = kl[i]
        o, h, l, c = candle["o"], candle["h"], candle["l"], candle["c"]
        body = abs(c - o)
        rng = h - l
        if rng <= 0:
            return
        highs = [k["h"] for k in kl]
        lows = [k["l"] for k in kl]
        closes = [k["c"] for k in kl]
        atr = _atr(highs, lows, closes)
        if atr <= 0:
            return

        is_displacement = body > self.displacement_atr_mult * atr and body > self.displacement_body_ratio * rng
        if not is_displacement:
            return

        direction = "bullish_ob" if c > o else "bearish_ob"
        opp_color = "bearish" if direction == "bullish_ob" else "bullish"

        # search back for last opposite candle
        for j in range(i - 1, max(i - self.lookback_candles - 1, 0) - 1, -1):
            prev = kl[j]
            prev_dir = "bullish" if prev["c"] > prev["o"] else "bearish"
            if prev_dir == opp_color:
                ob = OrderBlock(
                    symbol=symbol,
                    ob_type=direction,
                    high=prev["h"],
                    low=prev["l"],
                    formed_at=prev["ts"],
                    strength=round(body / atr, 2),
                )
                obs = self.order_blocks.setdefault(symbol, [])
                # avoid duplicates (same formed_at + type)
                if not any(o.formed_at == ob.formed_at and o.ob_type == ob.ob_type for o in obs):
                    obs.append(ob)
                    if len(obs) > self.max_obs_per_symbol:
                        obs.pop(0)
                    log.info("analytics.orderblock.detected", symbol=symbol, type=direction,
                             high=ob.high, low=ob.low, strength=ob.strength)
                    await self._publish(symbol)
                break

    async def _check_mitigation(self, symbol: str) -> None:
        """Mark OBs as mitigated when price returns into the zone."""
        kl = self.klines.get(symbol, [])
        if not kl:
            return
        current_high = kl[-1]["h"]
        current_low = kl[-1]["l"]
        obs = self.order_blocks.get(symbol, [])
        changed = False
        for ob in obs:
            if ob.mitigated:
                continue
            # price entered the zone
            if current_low <= ob.high and current_high >= ob.low:
                ob.mitigated = True
                ob.mitigated_at = int(time.time() * 1000)
                ob.price_at_mitigation = (current_high + current_low) / 2
                changed = True
                log.info("analytics.orderblock.mitigated", symbol=symbol, type=ob.ob_type,
                         price=ob.price_at_mitigation)
        if changed:
            await self._publish(symbol)

    async def _publish(self, symbol: str) -> None:
        obs = self.order_blocks.get(symbol, [])
        payload = {
            "symbol": symbol,
            "order_blocks": [ob.to_dict() for ob in obs],
            "ts": int(time.time() * 1000),
        }
        await self.emit(f"orderblocks.{symbol}", payload)

    # ------------------------------------------------------- read accessors
    def get_order_blocks(self, symbol: str, unmitigated_only: bool = False) -> list[OrderBlock]:
        obs = self.order_blocks.get(symbol, [])
        if unmitigated_only:
            return [ob for ob in obs if not ob.mitigated]
        return obs
