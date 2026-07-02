"""OKX V5 WebSocket connector.

Subscribes to:
  - books (orderbook, 5-depth push)
  - trades (public trades)
  - candle1m (1m klines)

Uses OKX's subscribe message protocol with channel + instId.
"""

from __future__ import annotations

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


class OkxConnector(BaseExchangeConnector):
    def __init__(self) -> None:
        super().__init__(name="okx", ws_base=settings.okx_ws)

    def stream_names(self, symbol: str) -> list[str]:
        # OKX channels: books, trades, candle1m
        return ["books", "trades", "candle1m"]

    def build_url(self, stream: str) -> str:
        return self.ws_base

    async def on_open(self, ws, symbol: str, stream: str) -> None:
        # OKX requires explicit subscribe with args
        inst_id = symbol.upper()
        args = [
            {"channel": "books", "instId": inst_id},
            {"channel": "trades", "instId": inst_id},
            {"channel": "candle1m", "instId": inst_id},
        ]
        sub_msg = {"op": "subscribe", "args": args}
        await ws.send(json.dumps(sub_msg))

    async def on_message(self, ws, symbol: str, stream: str, msg: dict) -> None:
        # OKX event format: {"arg": {"channel": ..., "instId": ...}, "data": [...]}
        arg = msg.get("arg", {})
        channel = arg.get("channel", "")
        data = msg.get("data", [])

        if channel == "books":
            await self._handle_depth(symbol, data)
        elif channel == "trades":
            await self._handle_trades(symbol, data)
        elif channel.startswith("candle"):
            await self._handle_kline(symbol, data)

    async def _handle_depth(self, symbol: str, data: list) -> None:
        # OKX books: data[0] = {"asks": [[price, size, ...]], "bids": [...], "ts": "..."}
        if not data:
            return
        book = data[0]
        bids = [BookLevel(price=float(r[0]), size=float(r[1])) for r in book.get("bids", []) if float(r[1]) > 0]
        asks = [BookLevel(price=float(r[0]), size=float(r[1])) for r in book.get("asks", []) if float(r[1]) > 0]
        if not bids and not asks:
            return
        ts = int(book.get("ts", 0))
        await self._emit(
            NormalizedBookUpdate(
                exchange=self.name,
                symbol=symbol.upper(),
                ts_ms=ts,
                bids=bids,
                asks=asks,
                last_update_id=ts,
                is_snapshot=False,
            )
        )

    async def _handle_trades(self, symbol: str, data: list) -> None:
        for t in data:
            side_str = t.get("side", "")
            is_buyer_maker = side_str == "sell"  # aggressor sell
            side = Side.SELL if is_buyer_maker else Side.BUY
            await self._emit(
                NormalizedTrade(
                    exchange=self.name,
                    symbol=symbol.upper(),
                    trade_id=str(t.get("ts", "")),
                    price=float(t.get("px", 0)),
                    size=float(t.get("sz", 0)),
                    ts_ms=int(t.get("ts", 0)),
                    side=side,
                    is_buyer_maker=is_buyer_maker,
                )
            )

    async def _handle_kline(self, symbol: str, data: list) -> None:
        # OKX candle: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        for k in data:
            await self._emit(
                NormalizedKline(
                    exchange=self.name,
                    symbol=symbol.upper(),
                    interval="1m",
                    open_time_ms=int(k[0]) if len(k) > 0 else 0,
                    close_time_ms=int(k[0]) + 60_000 if len(k) > 0 else 0,
                    open=float(k[1]) if len(k) > 1 else 0,
                    high=float(k[2]) if len(k) > 2 else 0,
                    low=float(k[3]) if len(k) > 3 else 0,
                    close=float(k[4]) if len(k) > 4 else 0,
                    volume=float(k[5]) if len(k) > 5 else 0,
                    is_closed=str(k[-1]) == "1" if len(k) > 8 else False,
                )
            )
