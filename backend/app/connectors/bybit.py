"""Bybit V5 WebSocket connector.

Subscribes to:
  - orderbook.50.{symbol} (L2 depth, 50 levels)
  - publicTrade.{symbol} (trades)
  - kline.1.{symbol} (1m klines)

Uses Bybit's subscribe message protocol (send JSON after connect).
"""

from __future__ import annotations

import asyncio
import json

from app.config import settings
from app.connectors.base import BaseExchangeConnector
from app.connectors.models import (
    BookLevel,
    NormalizedBookUpdate,
    NormalizedKline,
    NormalizedTrade,
    Side,
)
from app.utils.logging import get_logger

log = get_logger(__name__)


class BybitConnector(BaseExchangeConnector):
    def __init__(self) -> None:
        super().__init__(name="bybit", ws_base=settings.bybit_ws)

    def stream_names(self, symbol: str) -> list[str]:
        # Bybit uses a single connection with multiple topics
        return [f"orderbook.50.{symbol}", f"publicTrade.{symbol}", f"kline.1.{symbol}"]

    def build_url(self, stream: str) -> str:
        # Bybit uses a single endpoint; we connect once and subscribe to all topics
        return self.ws_base

    async def on_open(self, ws, symbol: str, stream: str) -> None:
        # Bybit requires an explicit subscribe message
        topics = self.stream_names(symbol)
        sub_msg = {"op": "subscribe", "args": topics}
        await ws.send(json.dumps(sub_msg))

    async def on_message(self, ws, symbol: str, stream: str, msg: dict) -> None:
        topic = msg.get("topic", "")
        data = msg.get("data", {})
        msg_type = msg.get("type", "")

        if topic.startswith("orderbook"):
            await self._handle_depth(symbol, topic, data, msg_type)
        elif topic.startswith("publicTrade"):
            await self._handle_trades(symbol, data)
        elif topic.startswith("kline"):
            await self._handle_kline(symbol, data)

    async def _handle_depth(self, symbol: str, topic: str, data: dict, msg_type: str) -> None:
        # Bybit orderbook: snapshot has type "snapshot", updates have "delta"
        is_snapshot = msg_type == "snapshot"
        bids: list[BookLevel] = []
        asks: list[BookLevel] = []

        if is_snapshot:
            bids = [BookLevel(price=float(r[0]), size=float(r[1])) for r in data.get("b", []) if float(r[1]) > 0]
            asks = [BookLevel(price=float(r[0]), size=float(r[1])) for r in data.get("a", []) if float(r[1]) > 0]
        else:
            # delta: {b: [{price, side, size}], a: [...], s: [...]}
            for r in data.get("b", []):
                price, size = float(r[0]), float(r[1])
                if size > 0:
                    bids.append(BookLevel(price=price, size=size))
            for r in data.get("a", []):
                price, size = float(r[0]), float(r[1])
                if size > 0:
                    asks.append(BookLevel(price=price, size=size))

        if not bids and not asks:
            return
        await self._emit(
            NormalizedBookUpdate(
                exchange=self.name,
                symbol=symbol.upper(),
                ts_ms=data.get("ts", 0),
                bids=bids,
                asks=asks,
                last_update_id=data.get("u"),
                is_snapshot=is_snapshot,
            )
        )

    async def _handle_trades(self, symbol: str, data: list) -> None:
        # publicTrade data is a list of trade objects
        for t in data:
            side_str = t.get("S", "")
            is_buyer_maker = side_str == "Sell"  # aggressor sell
            side = Side.SELL if is_buyer_maker else Side.BUY
            await self._emit(
                NormalizedTrade(
                    exchange=self.name,
                    symbol=symbol.upper(),
                    trade_id=str(t.get("i", "")),
                    price=float(t.get("p", 0)),
                    size=float(t.get("v", 0)),
                    ts_ms=t.get("T", 0),
                    side=side,
                    is_buyer_maker=is_buyer_maker,
                )
            )

    async def _handle_kline(self, symbol: str, data: list) -> None:
        for k in data:
            await self._emit(
                NormalizedKline(
                    exchange=self.name,
                    symbol=symbol.upper(),
                    interval="1m",
                    open_time_ms=int(k.get("start", 0)),
                    close_time_ms=int(k.get("end", 0)),
                    open=float(k.get("open", 0)),
                    high=float(k.get("high", 0)),
                    low=float(k.get("low", 0)),
                    close=float(k.get("close", 0)),
                    volume=float(k.get("volume", 0)),
                    is_closed=False,  # Bybit doesn't send a close flag; treat all as live
                )
            )
