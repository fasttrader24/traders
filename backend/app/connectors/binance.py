"""Binance WebSocket connector.

Subscribes to:
  - depth stream (diff orderbook) + REST snapshot reconciliation
  - aggTrade stream (prints)
  - kline stream (OHLCV)

All payloads are normalized into the common models.
"""

from __future__ import annotations

import asyncio
import json

import aiohttp

from app.config import settings
from app.connectors.base import BaseExchangeConnector
from app.connectors.models import (
    BookLevel,
    NormalizedBookUpdate,
    NormalizedKline,
    NormalizedTrade,
    Side,
)
from app.proxy.router import proxy_router
from app.utils.logging import get_logger

log = get_logger(__name__)

# Binance stream suffixes per feed
DEPTH_STREAM = "depth"  # diff depth @100ms
TRADE_STREAM = "aggTrade"
KLINE_STREAM = "kline_1m"


class BinanceConnector(BaseExchangeConnector):
    def __init__(self) -> None:
        super().__init__(name="binance", ws_base=settings.binance_ws)

    # ----------------------------------------------------- stream wiring
    def stream_names(self, symbol: str) -> list[str]:
        s = symbol.lower()
        return [
            f"{s}@{DEPTH_STREAM}@100ms",
            f"{s}@{TRADE_STREAM}",
            f"{s}@{KLINE_STREAM}",
        ]

    def build_url(self, stream: str) -> str:
        # combined stream: wss://stream.binance.com:9443/ws/<stream>
        return f"{self.ws_base}/{stream}"

    async def on_open(self, ws, symbol: str, stream: str) -> None:
        # Binance /ws/<stream> auto-subscribes; nothing to send.
        # For depth we fetch an initial snapshot via REST.
        if DEPTH_STREAM in stream:
            asyncio.create_task(self._fetch_snapshot(symbol))

    async def _fetch_snapshot(self, symbol: str) -> None:
        """Fetch L2 snapshot via REST and emit it as a snapshot book update."""
        url = f"{settings.binance_rest}/api/v3/depth?symbol={symbol.upper()}&limit=500"
        try:
            from app.utils.http import fetch_json_safe

            data, err = await fetch_json_safe(url, timeout=10.0)
            if err or not isinstance(data, dict):
                return
            bids, asks = self._levels_from_rows([data.get("bids", []), data.get("asks", [])])
            await self._emit(
                NormalizedBookUpdate(
                    exchange=self.name,
                    symbol=symbol.upper(),
                    ts_ms=data.get("lastUpdateId", 0),
                    bids=bids,
                    asks=asks,
                    last_update_id=data.get("lastUpdateId"),
                    is_snapshot=True,
                )
            )
            log.info("binance.snapshot", symbol=symbol, bid_levels=len(bids), ask_levels=len(asks))
        except Exception as e:  # noqa: BLE001
            log.error("binance.snapshot.failed", symbol=symbol, error=str(e))

    # ----------------------------------------------------- message parsing
    async def on_message(self, ws, symbol: str, stream: str, msg: dict) -> None:
        if "stream" not in msg:
            # single-stream /ws/<stream> frames have the payload at top level
            data = msg
        else:
            data = msg.get("data", msg)

        event_type = data.get("e") or stream.split("@")[-1]

        if event_type == "depthUpdate" or "depth" in stream:
            await self._handle_depth(symbol, data)
        elif event_type == "aggTrade" or "aggTrade" in stream:
            await self._handle_trade(symbol, data)
        elif event_type == "kline" or "kline" in stream:
            await self._handle_kline(symbol, data)

    async def _handle_depth(self, symbol: str, data: dict) -> None:
        bids, asks = self._levels_from_rows([data.get("b", []), data.get("a", [])])
        if not bids and not asks:
            return
        await self._emit(
            NormalizedBookUpdate(
                exchange=self.name,
                symbol=symbol.upper(),
                ts_ms=data.get("E", 0),
                bids=bids,
                asks=asks,
                last_update_id=data.get("u"),
                is_snapshot=False,
            )
        )

    async def _handle_trade(self, symbol: str, data: dict) -> None:
        is_maker = bool(data.get("m", False))
        side = Side.SELL if is_maker else Side.BUY  # aggressor side
        await self._emit(
            NormalizedTrade(
                exchange=self.name,
                symbol=symbol.upper(),
                trade_id=str(data.get("a", "")),
                price=float(data.get("p", 0)),
                size=float(data.get("q", 0)),
                ts_ms=data.get("T", 0),
                side=side,
                is_buyer_maker=is_maker,
            )
        )

    async def _handle_kline(self, symbol: str, data: dict) -> None:
        k = data.get("k", {})
        if not k:
            return
        await self._emit(
            NormalizedKline(
                exchange=self.name,
                symbol=symbol.upper(),
                interval=k.get("i", "1m"),
                open_time_ms=k.get("t", 0),
                close_time_ms=k.get("T", 0),
                open=float(k.get("o", 0)),
                high=float(k.get("h", 0)),
                low=float(k.get("l", 0)),
                close=float(k.get("c", 0)),
                volume=float(k.get("v", 0)),
                is_closed=bool(k.get("x", False)),
            )
        )
