"""Strategy 4: Absorption at key level.

Triggers when large volume is absorbed at a key level (OB zone, POC, or VA
edge) with a delta flip. Strong absorption = institutional limit orders
absorating aggressive flow = reversal.
"""

from __future__ import annotations

from app.signals.models import CandidateSignal, SignalSide
from app.signals.strategies.base import BaseStrategy


class AbsorptionStrategy(BaseStrategy):
    name = "absorption_key_level"
    weight = 0.20

    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        if not event_channel.startswith("absorption."):
            return None

        price = event.get("price", 0)
        candle_delta = event.get("candle_delta", 0)
        level_delta = event.get("level_delta", 0)
        level_bid = event.get("level_bid", 0)
        level_ask = event.get("level_ask", 0)

        if price <= 0:
            return None

        # Must be at a key level: OB, POC, or VA edge
        at_key_level = False
        key_level_name = ""

        # Check order blocks
        for ob in self.analytics.orderblocks.get_order_blocks(symbol, unmitigated_only=True):
            if ob.low <= price <= ob.high:
                at_key_level = True
                key_level_name = f"ob_{ob.ob_type}"
                break

        # Check volume profile POC / VA edges
        if not at_key_level:
            profile = self.analytics.volumeprofile.get_profile(symbol)
            if profile and profile.poc:
                tolerance = price * 0.001  # 0.1%
                if abs(price - profile.poc) <= tolerance:
                    at_key_level = True
                    key_level_name = "poc"
                elif profile.vah and abs(price - profile.vah) <= tolerance:
                    at_key_level = True
                    key_level_name = "vah"
                elif profile.val and abs(price - profile.val) <= tolerance:
                    at_key_level = True
                    key_level_name = "val"

        if not at_key_level:
            return None

        # Delta flip determines direction
        if candle_delta > 0 and level_delta < 0:
            # Buying absorbed by sellers -> short
            side = SignalSide.SHORT
        elif candle_delta < 0 and level_delta > 0:
            # Selling absorbed by buyers -> long
            side = SignalSide.LONG
        else:
            return None

        atr = self._atr(symbol) or (price * 0.001)
        entry = price
        if side == SignalSide.LONG:
            sl = price - 1.5 * atr
        else:
            sl = price + 1.5 * atr
        tps = self._build_tps(side, entry, sl, atr)

        total_vol = level_bid + level_ask
        confidence = min(70.0 + (total_vol / max(price, 1)) * 10, 85.0)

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
            factors=["absorption", "delta_flip", key_level_name],
        )
