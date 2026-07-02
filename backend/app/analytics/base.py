"""Base analytics subscriber.

Each analytics module extends BaseAnalytics and subscribes to the relevant
Redis pub/sub channels (trades, kline, book). The engine runs all subscribers
concurrently and they publish their derived events back to Redis.
"""

from __future__ import annotations

import asyncio
import json

import redis.asyncio as redis

from app.utils.logging import get_logger
from app.utils.redis import get_redis, publish

log = get_logger(__name__)


class BaseAnalytics:
    """Base class for analytics modules.

    Subclasses set `subscribe_patterns` (Redis pub/sub patterns) and
    implement `handle(channel, payload)`.
    """

    name: str = "base"
    subscribe_patterns: list[str] = []

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run())
        log.info("analytics.started", module=self.name, patterns=self.subscribe_patterns)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        r = get_redis()
        pubsub = r.pubsub()
        try:
            await pubsub.psubscribe(*self.subscribe_patterns)
            async for message in pubsub.listen():
                if not self._running:
                    break
                if message["type"] != "pmessage":
                    continue
                channel = message["channel"]
                if isinstance(channel, bytes):
                    channel = channel.decode()
                raw = message["data"]
                if isinstance(raw, bytes):
                    raw = raw.decode()
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                try:
                    await self.handle(channel, payload)
                except Exception as e:  # noqa: BLE001
                    log.error("analytics.handle.error", module=self.name, channel=channel, error=str(e))
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.punsubscribe(*self.subscribe_patterns)
            await pubsub.close()

    async def handle(self, channel: str, payload: dict) -> None:
        raise NotImplementedError

    async def emit(self, channel: str, payload: dict) -> None:
        await publish(channel, payload)
