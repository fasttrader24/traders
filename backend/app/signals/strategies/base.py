"""Base strategy class for signal strategies.

Each strategy subscribes to analytics events and evaluates whether the current
market context produces a CandidateSignal. The SignalEngine aggregates
candidates into final published signals.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.analytics.engine import analytics_engine
from app.marketdata.engine import marketdata_engine
from app.signals.models import CandidateSignal


class BaseStrategy(ABC):
    """Abstract signal strategy."""

    name: str
    weight: float  # contribution to confluence score (0..1)

    def __init__(self) -> None:
        self.analytics = analytics_engine
        self.marketdata = marketdata_engine

    @abstractmethod
    def evaluate(self, symbol: str, event_channel: str, event: dict) -> CandidateSignal | None:
        """Evaluate the latest analytics event for a symbol.

        Returns a CandidateSignal if the strategy triggers, else None.
        """
        raise NotImplementedError

    # ----------------------------------------------------- shared helpers
    def _current_price(self, symbol: str) -> float | None:
        ob = self.marketdata.get_orderbook(symbol)
        if ob is None:
            return None
        m = ob.metrics()
        return m.mid if m else None

    def _atr(self, symbol: str) -> float | None:
        st = self.analytics.indicators.get_state(symbol)
        return st.atr14 if st else None

    def _build_tps(self, side, entry: float, sl: float, atr: float) -> list[float]:
        """Build TP1/TP2/TP3 at 1R, 2R, 3R from entry."""
        risk = abs(entry - sl)
        if risk <= 0:
            return []
        direction = 1 if side.value == "long" else -1
        return [
            round(entry + direction * risk * 1.0, 8),
            round(entry + direction * risk * 2.0, 8),
            round(entry + direction * risk * 3.0, 8),
        ]
