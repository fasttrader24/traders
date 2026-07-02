"""Strategy 6: Volume spike + Order Block.

Triggers when anomalous volume occurs into an unmitigated OB zone. Volume spike
into a key zone = institutional interest = potential reversal.
"""

from __future__ import annotations

from app.signals.models import CandidateSignal, SignalSide
from app.signals.strategies.base import BaseStrategy


class VolumeSpikeObStrategy(BaseStrategy):
    name = "volume_spike_ob"
    weight = 0.15

    # Volume must exceed N× the average candle volume
    volume_mult = 2.5

    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        if not event_channel.startswith("footprint."):
            return None
        if not event.get("is_closed", False):
            return None

        history = self.analytics.orderflow.get_history(symbol, n=20)
        if len(history) < 5:
            return None

        current = history[-1]
        current_vol = current.total_buy + current.total_sell
        if current_vol <= 0:
            return None

        avg_vol = sum(c.total_buy + c.total_sell for c in history[:-1]) / max(len(history) - 1, 1)
        if avg_vol <= 0 or current_vol < self.volume_mult * avg_vol:
            return None

        # Must be near an unmitigated OB
        mid_price = (current.high + current.low) / 2
        nearby_ob = None
        for ob in self.analytics.orderblocks.get_order_blocks(symbol, unmitigated_only=True):
            if ob.low <= mid_price <= ob.high:
                nearby_ob = ob
                break
        if nearby_ob is None:
            return None

        # Direction from OB type
        if nearby_ob.ob_type == "bullish_ob":
            side = SignalSide.LONG
        else:
            side = SignalSide.SHORT

        atr = self._atr(symbol) or (mid_price * 0.001)
        entry = (nearby_ob.low + nearby_ob.high) / 2
        if side == SignalSide.LONG:
            sl = nearby_ob.low - 1.5 * atr
        else:
            sl = nearby_ob.high + 1.5 * atr
        tps = self._build_tps(side, entry, sl, atr)

        vol_ratio = round(current_vol / avg_vol, 2)
        confidence = min(62.0 + vol_ratio * 3, 78.0)

        return CandidateSignal(
            symbol=symbol,
            side=side,
            strategy=self.name,
            weight=self.weight,
            confidence=confidence,
            entry_low=nearby_ob.low,
            entry_high=nearby_ob.high,
            stop_loss=round(sl, 8),
            take_profits=tps,
            factors=[
                f"volume_spike_{vol_ratio}x",
                f"ob_{nearby_ob.ob_type}",
            ],
        )
