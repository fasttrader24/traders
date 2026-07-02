"""Depth Heatmap (Bookmap-style).

Samples the L2 orderbook at regular intervals and stores a rolling ring
buffer of (timestamp, [(price, volume), ...]) per symbol. The frontend
renders this as a 2D heatmap (time x price, intensity = volume).

Subscribes to the book channel. Publishes heatmap.{symbol} deltas.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass

from app.analytics.base import BaseAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)

SAMPLE_INTERVAL_S = 0.1  # 10 samples/sec
MAX_SAMPLES = 600  # ~60s of history at 10/s
LEVELS_PER_SIDE = 50


@dataclass
class HeatmapSample:
    ts: int  # ms
    bids: list[list[float]]  # [[price, vol], ...]
    asks: list[list[float]]


class HeatmapAnalytics(BaseAnalytics):
    """Maintains a rolling depth heatmap per symbol."""

    name = "heatmap"
    subscribe_patterns = ["md.*.book"]

    def __init__(self) -> None:
        super().__init__()
        # symbol -> deque of HeatmapSample
        self.buffers: dict[str, deque] = {}
        # symbol -> latest book snapshot (for sampling)
        self.latest_book: dict[str, dict] = {}
        self._sample_task: asyncio.Task | None = None

    async def start(self) -> None:
        await super().start()
        self._sample_task = asyncio.create_task(self._sample_loop())

    async def stop(self) -> None:
        if self._sample_task:
            self._sample_task.cancel()
            await asyncio.gather(self._sample_task, return_exceptions=True)
        await super().stop()

    async def handle(self, channel: str, payload: dict) -> None:
        if not channel.endswith(".book"):
            return
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        # store latest snapshot for sampling
        self.latest_book[symbol] = payload

    async def _sample_loop(self) -> None:
        """Sample the latest book every SAMPLE_INTERVAL_S and publish deltas."""
        while self._running:
            await asyncio.sleep(SAMPLE_INTERVAL_S)
            now_ms = int(time.time() * 1000)
            for symbol, book in list(self.latest_book.items()):
                bids = book.get("bids", [])[:LEVELS_PER_SIDE]
                asks = book.get("asks", [])[:LEVELS_PER_SIDE]
                if not bids and not asks:
                    continue
                sample = HeatmapSample(ts=now_ms, bids=bids, asks=asks)
                buf = self.buffers.setdefault(symbol, deque(maxlen=MAX_SAMPLES))
                buf.append(sample)
                # publish the latest sample (delta) — frontend accumulates
                await self.emit(f"heatmap.{symbol}", {
                    "symbol": symbol,
                    "ts": now_ms,
                    "bids": bids,
                    "asks": asks,
                })

    # ------------------------------------------------------- read accessors
    def get_samples(self, symbol: str, n: int = 100) -> list[HeatmapSample]:
        buf = self.buffers.get(symbol)
        if not buf:
            return []
        return list(buf)[-n:]
