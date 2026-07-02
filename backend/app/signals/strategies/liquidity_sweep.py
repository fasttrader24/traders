"""Strategy 2: Liquidity sweep reversal.

Triggers when a BSL/SSL is swept and reclaimed, combined with CVD divergence.
Sweep + reclaim = stops grabbed, smart money enters opposite direction.
"""

from __future__ import annotations

from app.signals.models import CandidateSignal, SignalSide
from app.signals.strategies.base import BaseStrategy


class LiquiditySweepStrategy(BaseStrategy):
    name = "liquidity_sweep"
    weight = 0.30

    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        if not event_channel.startswith("sweep."):
            return None

        side_str = event.get("side", "")
        level = event.get("level", 0)
        reclaim = event.get("reclaim_price", 0)
        if level <= 0 or reclaim <= 0:
            return None

        # BSL swept (price went above, closed below) -> short reversal
        # SSL swept (price went below, closed above) -> long reversal
        if side_str == "bsl_sweep":
            side = SignalSide.SHORT
        elif side_str == "ssl_sweep":
            side = SignalSide.LONG
        else:
            return None

        # Confirm with CVD divergence
        cvd = self.analytics.orderflow.get_cvd(symbol)
        history = self.analytics.orderflow.get_history(symbol, n=10)
        cvd_diverging = False
        if len(history) >= 2:
            # Simple divergence: recent CVD change opposite to sweep direction
            recent_deltas = [c.delta for c in history[-3:]]
            if side == SignalSide.LONG and recent_deltas and sum(recent_deltas) < 0:
                cvd_diverging = True  # selling exhausted while SSL swept
            elif side == SignalSide.SHORT and recent_deltas and sum(recent_deltas) > 0:
                cvd_diverging = True  # buying exhausted while BSL swept

        confidence = 68.0
        if cvd_diverging:
            confidence = 78.0

        atr = self._atr(symbol) or (reclaim * 0.001)
        entry = reclaim
        if side == SignalSide.LONG:
            sl = level - 1.5 * atr
        else:
            sl = level + 1.5 * atr
        tps = self._build_tps(side, entry, sl, atr)

        factors = [f"{side_str}_reclaim"]
        if cvd_diverging:
            factors.append("cvd_divergence")

        return CandidateSignal(
            symbol=symbol,
            side=side,
            strategy=self.name,
            weight=self.weight,
            confidence=confidence,
            entry_low=round(min(entry, level), 8),
            entry_high=round(max(entry, level), 8),
            stop_loss=round(sl, 8),
            take_profits=tps,
            factors=factors,
        )
