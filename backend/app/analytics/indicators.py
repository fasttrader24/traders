"""Standard technical indicators — RSI, EMA, VWAP, ATR.

Subscribes to kline + trades channels. Maintains rolling indicator state
per symbol and publishes indicators.{symbol} on candle close.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)


@dataclass
class IndicatorState:
    symbol: str
    ema9: float | None = None
    ema21: float | None = None
    ema50: float | None = None
    ema200: float | None = None
    rsi14: float | None = None
    vwap: float | None = None
    atr14: float | None = None
    ts: int = 0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "ema9": self.ema9,
            "ema21": self.ema21,
            "ema50": self.ema50,
            "ema200": self.ema200,
            "rsi14": self.rsi14,
            "vwap": self.vwap,
            "atr14": self.atr14,
            "ts": self.ts,
        }


def _ema_update(prev: float | None, price: float, period: int) -> float:
    k = 2 / (period + 1)
    if prev is None:
        return price
    return price * k + prev * (1 - k)


class IndicatorsAnalytics(BaseAnalytics):
    """Computes EMA, RSI, VWAP, ATR per symbol."""

    name = "indicators"
    subscribe_patterns = ["md.*.kline", "md.*.trades"]

    def __init__(self) -> None:
        super().__init__()
        self.states: dict[str, IndicatorState] = {}
        # RSI state
        self._gains: dict[str, deque] = {}
        self._losses: dict[str, deque] = {}
        self._prev_close: dict[str, float] = {}
        # VWAP state (session)
        self._vwap_pv: dict[str, float] = 0.0  # placeholder
        self._vwap_vol: dict[str, dict] = {}  # symbol -> {pv, vol}

    async def handle(self, channel: str, payload: dict) -> None:
        if channel.endswith(".kline"):
            await self._on_kline(payload)
        elif channel.endswith(".trades"):
            await self._on_trade(payload)

    async def _on_kline(self, payload: dict) -> None:
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        # Support both short (o/h/l/c from MarketDataEngine) and full
        # (open/high/low/close from ScreenerEngine) field name formats.
        close = payload.get("c", payload.get("close", 0))
        high = payload.get("h", payload.get("high", 0))
        low = payload.get("l", payload.get("low", 0))
        ts = payload.get("open_time", payload.get("ts", 0))
        st = self.states.setdefault(symbol, IndicatorState(symbol=symbol))

        # EMAs
        st.ema9 = _ema_update(st.ema9, close, 9)
        st.ema21 = _ema_update(st.ema21, close, 21)
        st.ema50 = _ema_update(st.ema50, close, 50)
        st.ema200 = _ema_update(st.ema200, close, 200)

        # RSI (Wilder's)
        prev = self._prev_close.get(symbol)
        if prev is not None and prev > 0:
            change = close - prev
            gain = max(change, 0)
            loss = max(-change, 0)
            gains = self._gains.setdefault(symbol, deque(maxlen=14))
            losses = self._losses.setdefault(symbol, deque(maxlen=14))
            gains.append(gain)
            losses.append(loss)
            if len(gains) == 14:
                avg_gain = sum(gains) / 14
                avg_loss = sum(losses) / 14
                if avg_loss == 0:
                    st.rsi14 = 100.0
                else:
                    rs = avg_gain / avg_loss
                    st.rsi14 = 100 - (100 / (1 + rs))
        self._prev_close[symbol] = close

        # ATR (simple, last 14)
        # stored per kline; approximate using recent closes
        st.atr14 = _approx_atr(symbol, high, low, close)

        st.ts = ts

        # publish on candle close
        if payload.get("closed", False):
            await self.emit(f"indicators.{symbol}", st.to_dict())

    async def _on_trade(self, payload: dict) -> None:
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        price = payload.get("price", 0)
        size = payload.get("size", 0)
        vwap_state = self._vwap_vol.setdefault(symbol, {"pv": 0.0, "vol": 0.0})
        vwap_state["pv"] += price * size
        vwap_state["vol"] += size
        if vwap_state["vol"] > 0:
            st = self.states.setdefault(symbol, IndicatorState(symbol=symbol))
            st.vwap = vwap_state["pv"] / vwap_state["vol"]

    # ------------------------------------------------------- read accessors
    def get_state(self, symbol: str) -> IndicatorState | None:
        return self.states.get(symbol)


# module-level rolling ATR storage
_atr_highs: dict[str, deque] = {}
_atr_lows: dict[str, deque] = {}
_atr_closes: dict[str, deque] = {}


def _approx_atr(symbol: str, high: float, low: float, close: float) -> float | None:
    """Compute ATR(14) from rolling candle data."""
    highs = _atr_highs.setdefault(symbol, deque(maxlen=15))
    lows = _atr_lows.setdefault(symbol, deque(maxlen=15))
    closes = _atr_closes.setdefault(symbol, deque(maxlen=15))
    highs.append(high)
    lows.append(low)
    closes.append(close)
    if len(closes) < 2:
        return None
    trs: list[float] = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    period = min(14, len(trs))
    return sum(trs[-period:]) / period if period > 0 else None
