"""Signal data models — CandidateSignal and published Signal.

A CandidateSignal is emitted by a single strategy. The SignalEngine aggregates
candidates for the same symbol+side within a short window into a final Signal
when confluence thresholds are met.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class SignalSide(str, Enum):
    LONG = "long"
    SHORT = "short"


class SignalStatus(str, Enum):
    ACTIVE = "active"
    TRIGGERED = "triggered"
    HIT_TP1 = "hit_tp1"
    HIT_TP2 = "hit_tp2"
    HIT_TP3 = "hit_tp3"
    HIT_SL = "hit_sl"
    CLOSED_WIN = "closed_win"
    CLOSED_LOSS = "closed_loss"
    EXPIRED = "expired"


@dataclass
class CandidateSignal:
    """A candidate emitted by a single strategy."""

    symbol: str
    side: SignalSide
    strategy: str
    weight: float
    confidence: float  # 0..100
    entry_low: float
    entry_high: float
    stop_loss: float
    take_profits: list[float]  # TP1, TP2, TP3
    factors: list[str]
    timeframe: str = "1m"
    ts: int = field(default_factory=lambda: int(time.time() * 1000))

    @property
    def weighted_score(self) -> float:
        return self.weight * self.confidence


@dataclass
class Signal:
    """A published signal — result of confluence aggregation."""

    id: str
    symbol: str
    side: SignalSide
    entry_low: float
    entry_high: float
    stop_loss: float
    take_profits: list[float]
    confidence: float  # 0..100
    risk_reward: float
    agreement: int  # number of agreeing strategies
    factors: list[str]
    strategies: list[str]
    timeframe: str
    status: SignalStatus = SignalStatus.ACTIVE
    created_at: int = field(default_factory=lambda: int(time.time() * 1000))
    updated_at: int = field(default_factory=lambda: int(time.time() * 1000))
    expires_at: int = 0  # kept for backward compat; no longer used for expiry
    # --- SL/TP tracking ---
    entry_price: float = 0.0  # actual fill price (0 = not yet entered)
    entry_at: int = 0  # timestamp when entry was confirmed
    exit_price: float = 0.0  # price at which SL/TP was hit
    exit_at: int = 0  # timestamp of exit
    pnl_pct: float = 0.0  # profit/loss percentage at exit
    hit_tp: int = 0  # which TP was hit (0=none, 1/2/3)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "side": self.side.value,
            "entry_low": self.entry_low,
            "entry_high": self.entry_high,
            "stop_loss": self.stop_loss,
            "take_profits": self.take_profits,
            "confidence": round(self.confidence, 1),
            "risk_reward": round(self.risk_reward, 2),
            "agreement": self.agreement,
            "factors": self.factors,
            "strategies": self.strategies,
            "timeframe": self.timeframe,
            "status": self.status.value,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "entry_price": self.entry_price,
            "entry_at": self.entry_at,
            "exit_price": self.exit_price,
            "exit_at": self.exit_at,
            "pnl_pct": round(self.pnl_pct, 2),
            "hit_tp": self.hit_tp,
        }


def new_signal_id() -> str:
    return uuid.uuid4().hex[:12]
