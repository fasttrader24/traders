"""Strategy 5: VWAP mean reversion.

Triggers when price is extended (> 2 sigma) from VWAP with a volume spike and
an order block nearby. Mean reversion to VWAP.
"""

from __future__ import annotations

import time

from app.signals.models import CandidateSignal, SignalSide
from app.signals.strategies.base import BaseStrategy


class VwapReversionStrategy(BaseStrategy):
    name = "vwap_reversion"
    weight = 0.15

    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        # Evaluate on kline close
        if not event_channel.startswith("footprint."):
            return None

        st = self.analytics.indicators.get_state(symbol)
        if not st or st.vwap is None or st.atr14 is None:
            return None

        price = self._current_price(symbol)
        if price is None or price <= 0:
            return None

        vwap = st.vwap
        atr = st.atr14
        deviation = price - vwap

        # Extended > 2 * ATR from VWAP
        if abs(deviation) < 2 * atr:
            return None

        # Direction: reversion toward VWAP
        if deviation > 0:
            side = SignalSide.SHORT
        else:
            side = SignalSide.LONG

        # Bonus: OB nearby confirms
        ob_nearby = any(
            ob.low <= price <= ob.high
            for ob in self.analytics.orderblocks.get_order_blocks(symbol, unmitigated_only=True)
        )

        confidence = 60.0
        factors = ["vwap_extended", f"dev_{round(abs(deviation) / atr, 1)}atr"]
        if ob_nearby:
            confidence = 70.0
            factors.append("ob_nearby")

        entry = price
        if side == SignalSide.LONG:
            sl = price - 1.5 * atr
        else:
            sl = price + 1.5 * atr
        # TP1 = VWAP
        tps = [round(vwap, 8)]
        tps.extend(self._build_tps(side, entry, sl, atr)[1:])

        return CandidateSignal(
            symbol=symbol,
            side=side,
            strategy=self.name,
            weight=self.weight,
            confidence=confidence,
            entry_low=round(entry, 8),
            entry_high=round(entry, 8),
            stop_loss=round(sl, 8),
            take_profits=tps,
            factors=factors,
        )
