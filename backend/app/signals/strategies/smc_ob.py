"""Strategy 1: SMC Order Block retest.

Triggers when price taps an unmitigated order block zone and order-flow
confirms absorption (delta flip at high-volume level). This is the core
"order block with high volume = reversal prediction" feature.
"""

from __future__ import annotations

from app.signals.models import CandidateSignal, SignalSide
from app.signals.strategies.base import BaseStrategy


class SmcOrderBlockStrategy(BaseStrategy):
    name = "smc_ob_retest"
    weight = 0.30

    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        # Trigger on absorption events (delta flip inside a zone)
        if not event_channel.startswith("absorption."):
            return None

        price = event.get("price", 0)
        candle_delta = event.get("candle_delta", 0)
        level_delta = event.get("level_delta", 0)

        # Find an unmitigated OB near this price
        obs = self.analytics.orderblocks.get_order_blocks(symbol, unmitigated_only=True)
        nearby_ob = None
        for ob in obs:
            if ob.low <= price <= ob.high:
                nearby_ob = ob
                break
        if nearby_ob is None:
            return None

        # Determine side from OB type + delta flip
        if nearby_ob.ob_type == "bullish_ob" and candle_delta < 0 and level_delta > 0:
            # Bullish OB, selling into it absorbed -> long
            side = SignalSide.LONG
        elif nearby_ob.ob_type == "bearish_ob" and candle_delta > 0 and level_delta < 0:
            # Bearish OB, buying into it absorbed -> short
            side = SignalSide.SHORT
        else:
            return None

        atr = self._atr(symbol) or (price * 0.001)
        entry = (nearby_ob.low + nearby_ob.high) / 2
        if side == SignalSide.LONG:
            sl = nearby_ob.low - 1.5 * atr
        else:
            sl = nearby_ob.high + 1.5 * atr
        tps = self._build_tps(side, entry, sl, atr)

        return CandidateSignal(
            symbol=symbol,
            side=side,
            strategy=self.name,
            weight=self.weight,
            confidence=72.0,
            entry_low=nearby_ob.low,
            entry_high=nearby_ob.high,
            stop_loss=round(sl, 8),
            take_profits=tps,
            factors=[
                f"unmitigated_{nearby_ob.ob_type}",
                "absorption_delta_flip",
                f"ob_strength_{nearby_ob.strength}",
            ],
        )
