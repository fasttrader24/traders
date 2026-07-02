"""Normalized market data models shared across all exchange connectors.

Every exchange connector (Binance, Bybit, OKX) converts its native payloads into
these common types so the rest of the system is exchange-agnostic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class FeedType(str, Enum):
    TRADE = "trade"
    BOOK = "book"
    KLINE = "kline"


@dataclass(slots=True)
class NormalizedTrade:
    """A single executed trade (print)."""

    exchange: str
    symbol: str
    trade_id: str
    price: float
    size: float
    ts_ms: int
    side: Side  # aggressor side
    is_buyer_maker: bool = False

    def to_dict(self) -> dict:
        return {
            "exchange": self.exchange,
            "symbol": self.symbol,
            "trade_id": self.trade_id,
            "price": self.price,
            "size": self.size,
            "ts": self.ts_ms,
            "side": self.side.value,
            "is_buyer_maker": self.is_buyer_maker,
        }


@dataclass(slots=True)
class BookLevel:
    price: float
    size: float


@dataclass(slots=True)
class NormalizedBookUpdate:
    """An incremental orderbook update (one or many levels changed)."""

    exchange: str
    symbol: str
    ts_ms: int
    bids: list[BookLevel] = field(default_factory=list)  # [(price, size), ...]; size 0 = delete
    asks: list[BookLevel] = field(default_factory=list)
    last_update_id: int | None = None
    is_snapshot: bool = False

    def to_dict(self) -> dict:
        return {
            "exchange": self.exchange,
            "symbol": self.symbol,
            "ts": self.ts_ms,
            "bids": [[lv.price, lv.size] for lv in self.bids],
            "asks": [[lv.price, lv.size] for lv in self.asks],
            "last_update_id": self.last_update_id,
            "is_snapshot": self.is_snapshot,
        }


@dataclass(slots=True)
class NormalizedKline:
    """An OHLCV candle (closed or in-progress)."""

    exchange: str
    symbol: str
    interval: str  # e.g. "1m", "5m", "1s"
    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_closed: bool = False

    def to_dict(self) -> dict:
        return {
            "exchange": self.exchange,
            "symbol": self.symbol,
            "interval": self.interval,
            "open_time": self.open_time_ms,
            "close_time": self.close_time_ms,
            "o": self.open,
            "h": self.high,
            "l": self.low,
            "c": self.close,
            "v": self.volume,
            "closed": self.is_closed,
        }


# Convenience type aliases
MarketEvent = NormalizedTrade | NormalizedBookUpdate | NormalizedKline
ExchangeName = Literal["binance", "bybit", "okx", "oanda", "polygon"]
