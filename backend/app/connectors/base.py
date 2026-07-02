"""Base exchange connector.

Defines the common lifecycle (connect, subscribe, reconnect with backoff) and
the async queue that the MarketDataEngine consumes. Concrete connectors
(Binance, Bybit, OKX) implement the exchange-specific parsing.
"""

from __future__ import annotations

import asyncio
import json
import random
from abc import ABC, abstractmethod
from typing import AsyncIterator

import websockets
from websockets.asyncio.client import connect as ws_connect

from app.config import settings
from app.connectors.models import (
    BookLevel,
    ExchangeName,
    NormalizedBookUpdate,
    NormalizedKline,
    NormalizedTrade,
)
from app.proxy.router import proxy_router
from app.utils.logging import get_logger

log = get_logger(__name__)


class BaseExchangeConnector(ABC):
    """Abstract connector that maintains a WebSocket to an exchange."""

    name: ExchangeName
    ws_base: str

    def __init__(self, name: ExchangeName, ws_base: str) -> None:
        self.name = name
        self.ws_base = ws_base
        self._tasks: list[asyncio.Task] = []
        self._out_queue: asyncio.Queue = asyncio.Queue(maxsize=10000)
        self._running = False

    # ----------------------------------------------------------- lifecycle
    async def start(self, symbols: list[str]) -> None:
        """Start a background task per subscription stream."""
        self._running = True
        for symbol in symbols:
            streams = self.stream_names(symbol)
            for stream in streams:
                url = self.build_url(stream)
                task = asyncio.create_task(self._run_with_reconnect(url, symbol, stream))
                self._tasks.append(task)
        log.info("connector.started", exchange=self.name, symbols=symbols)

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        log.info("connector.stopped", exchange=self.name)

    # ----------------------------------------------------- reconnect loop
    async def _run_with_reconnect(self, url: str, symbol: str, stream: str) -> None:
        backoff = 1.0
        while self._running:
            try:
                await self._connect_and_listen(url, symbol, stream)
                backoff = 1.0  # reset on clean close
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "connector.stream.error",
                    exchange=self.name,
                    symbol=symbol,
                    stream=stream,
                    error=str(e),
                    backoff=round(backoff, 2),
                )
                await proxy_router.report_failure(await proxy_router.current())
                await asyncio.sleep(backoff + random.uniform(0, 0.5))
                backoff = min(backoff * 2, 30.0)

    async def _connect_and_listen(self, url: str, symbol: str, stream: str) -> None:
        sock_factory = await proxy_router.ws_socket_factory()
        connect_kwargs: dict = {"ping_interval": 20, "ping_timeout": 10, "max_size": 2**22}
        if sock_factory is not None:
            connect_kwargs["sock"] = sock_factory

        async with ws_connect(url, **connect_kwargs) as ws:  # type: ignore[arg-type]
            log.info("connector.connected", exchange=self.name, symbol=symbol, stream=stream)
            await proxy_router.report_success(await proxy_router.current())
            await self.on_open(ws, symbol, stream)
            async for raw in ws:
                if not self._running:
                    break
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await self.on_message(ws, symbol, stream, msg)

    # --------------------------------------------------------- emit helpers
    async def _emit(self, event) -> None:
        try:
            self._out_queue.put_nowait(event)
        except asyncio.QueueFull:
            # drop oldest to keep latency low
            try:
                self._out_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._out_queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def events(self) -> AsyncIterator:
        """Iterate over normalized events (consumed by MarketDataEngine)."""
        return self._out_queue

    # ----------------------------------------------------- abstract methods
    @abstractmethod
    def stream_names(self, symbol: str) -> list[str]:
        """Return the exchange-specific stream identifiers for a symbol."""

    @abstractmethod
    def build_url(self, stream: str) -> str:
        """Build the full WebSocket URL for a stream."""

    @abstractmethod
    async def on_open(self, ws, symbol: str, stream: str) -> None:
        """Called after the WS opens — send any subscribe frames if needed."""

    @abstractmethod
    async def on_message(self, ws, symbol: str, stream: str, msg: dict) -> None:
        """Parse a raw message and emit normalized events via _emit()."""

    # --------------------------------------------------- shared helpers
    @staticmethod
    def _levels_from_rows(rows: list[list[str | float]]) -> tuple[list[BookLevel], list[BookLevel]]:
        """Split a [bids, asks] payload into BookLevel lists."""
        bids = [BookLevel(price=float(r[0]), size=float(r[1])) for r in rows[0] if float(r[1]) > 0]
        asks = [BookLevel(price=float(r[0]), size=float(r[1])) for r in rows[1] if float(r[1]) > 0]
        return bids, asks
