"""Strategy 3: CVD / Price divergence.

Triggers when price makes a lower low / higher high but CVD makes the opposite
(exhaustion). Bullish divergence: price LL, CVD HL -> long. Bearish: price HH,
CVD LH -> short.
"""

from __future__ import annotations

from app.signals.models import CandidateSignal, SignalSide
from app.signals.strategies.base import BaseStrategy


class CvdDivergenceStrategy(BaseStrategy):
    name = "cvd_divergence"
    weight = 0.20

    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        # Evaluate on footprint close (candle close)
        if not event_channel.startswith("footprint."):
            return None
        if not event.get("is_closed", False):
            return None

        history = self.analytics.orderflow.get_history(symbol, n=30)
        if len(history) < 6:
            return None

        # Find recent swing lows/highs in price and corresponding CVD
        recent = history[-6:]
        prices = [c.low for c in recent]
        cvds = [c.delta for c in recent]

        price_idx_min = prices.index(min(prices))
        price_idx_max = prices.index(max(prices))

        # Bullish divergence: price lower low, CVD higher low
        if price_idx_min == len(prices) - 1 and price_idx_min > 0:
            prev_low_idx = price_idx_min - 1
            if prices[prev_low_idx] > prices[price_idx_min] and cvds[prev_low_idx] < cvds[price_idx_min]:
                return self._build(symbol, SignalSide.LONG, recent[-1].close, prices[price_idx_min])

        # Bearish divergence: price higher high, CVD lower high
        if price_idx_max == len(prices) - 1 and price_idx_max > 0:
            prev_high_idx = price_idx_max - 1
            if prices[prev_high_idx] < prices[price_idx_max] and cvds[prev_high_idx] > cvds[price_idx_max]:
                return self._build(symbol, SignalSide.SHORT, recent[-1].close, prices[price_idx_max])

        return None

    def _build(self, symbol: str, side: SignalSide, entry: float, ref_price: float) -> CandidateSignal:
        atr = self._atr(symbol) or (entry * 0.001)
        if side == SignalSide.LONG:
            sl = ref_price - 1.5 * atr
        else:
            sl = ref_price + 1.5 * atr
        tps = self._build_tps(side, entry, sl, atr)
        return CandidateSignal(
            symbol=symbol,
            side=side,
            strategy=self.name,
            weight=self.weight,
            confidence=65.0,
            entry_low=round(entry, 8),
            entry_high=round(entry, 8),
            stop_loss=round(sl, 8),
            take_profits=tps,
            factors=["cvd_price_divergence", "exhaustion"],
        )
