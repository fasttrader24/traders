"""Redis client helpers (async).

Provides a shared redis.asyncio client and pub/sub helpers used by the
MarketDataEngine and the WebSocket hub.
"""

from __future__ import annotations

import json
from typing import Any

import redis.asyncio as redis

from app.config import settings
from app.utils.logging import get_logger

log = get_logger(__name__)

_pool: redis.ConnectionPool | None = None


def get_redis() -> redis.Redis:
    global _pool
    if _pool is None:
        _pool = redis.ConnectionPool.from_url(settings.redis_url, decode_responses=True, max_connections=64)
    return redis.Redis(connection_pool=_pool)


async def close_redis() -> None:
    global _pool
    if _pool is not None:
        await _pool.disconnect(inuse_connections=True)
        _pool = None


# ----------------------------------------------------------- pub/sub helpers
async def publish(channel: str, payload: dict[str, Any]) -> None:
    r = get_redis()
    await r.publish(channel, json.dumps(payload, separators=(",", ":")))


async def set_json(key: str, value: dict[str, Any], ttl: int | None = None) -> None:
    r = get_redis()
    await r.set(key, json.dumps(value, separators=(",", ":")), ex=ttl)


async def get_json(key: str) -> dict[str, Any] | None:
    r = get_redis()
    raw = await r.get(key)
    if raw is None:
        return None
    return json.loads(raw)
