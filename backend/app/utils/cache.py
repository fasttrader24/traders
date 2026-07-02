"""Performance utilities — Redis-backed response caching and throttling.

Provides a decorator that caches FastAPI endpoint responses in Redis with a
configurable TTL. This dramatically reduces load for expensive analytics
computations (volume profile, heatmap, footprint history) that are polled
frequently by multiple clients viewing the same symbol.

Usage:
    from app.utils.cache import cached

    @router.get("/volumeprofile/{symbol}")
    @cached(ttl=5, key_prefix="vp")
    async def get_volume_profile(symbol: str) -> dict:
        ...
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
from typing import Any, Awaitable, Callable

from app.utils.logging import get_logger
from app.utils.redis import get_redis

log = get_logger(__name__)


def _make_key(prefix: str, args: tuple, kwargs: dict) -> str:
    """Build a cache key from the function args."""
    # extract the path parameter (usually first positional arg after self)
    raw = f"{prefix}:{args}:{sorted(kwargs.items())}"
    return hashlib.md5(raw.encode()).hexdigest()[:16]


def cached(ttl: int = 5, key_prefix: str = "cache") -> Callable:
    """Decorator: cache the return value of an async endpoint in Redis.

    Args:
        ttl: cache time-to-live in seconds
        key_prefix: namespace prefix for the cache key
    """

    def decorator(func: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            # skip cache if explicitly disabled
            if kwargs.get("_no_cache"):
                kwargs.pop("_no_cache", None)
                return await func(*args, **kwargs)

            cache_key = f"{key_prefix}:{_make_key(func.__name__, args, kwargs)}"
            r = get_redis()

            # try cache
            try:
                cached_raw = await r.get(cache_key)
                if cached_raw:
                    if isinstance(cached_raw, bytes):
                        cached_raw = cached_raw.decode()
                    return json.loads(cached_raw)
            except Exception as e:  # noqa: BLE001
                log.debug("cache.read.error", key=cache_key, error=str(e))

            # compute
            result = await func(*args, **kwargs)

            # store
            try:
                await r.set(cache_key, json.dumps(result, default=str), ex=ttl)
            except Exception as e:  # noqa: BLE001
                log.debug("cache.write.error", key=cache_key, error=str(e))

            return result

        return wrapper

    return decorator


class RateLimiter:
    """Simple per-key rate limiter using Redis INCR with TTL.

    Useful for throttling expensive endpoints or admin actions.
    """

    @staticmethod
    async def check(
        key: str, max_calls: int, window_s: int
    ) -> tuple[bool, int]:
        """Check if a key is within rate limit.

        Returns (allowed, remaining_calls).
        """
        r = get_redis()
        redis_key = f"ratelimit:{key}"
        try:
            current = await r.incr(redis_key)
            if current == 1:
                await r.expire(redis_key, window_s)
            remaining = max(0, max_calls - current)
            return current <= max_calls, remaining
        except Exception as e:  # noqa: BLE001
            log.warning("ratelimit.error", key=key, error=str(e))
            return True, max_calls  # fail open


rate_limiter = RateLimiter()


async def invalidate_cache(prefix: str) -> int:
    """Invalidate all cache entries with a given prefix.

    Uses SCAN to find matching keys (non-blocking).
    Returns count of deleted keys.
    """
    r = get_redis()
    deleted = 0
    try:
        async for key in r.scan_iter(match=f"{prefix}:*", count=100):
            await r.delete(key)
            deleted += 1
    except Exception as e:  # noqa: BLE001
        log.debug("cache.invalidate.error", prefix=prefix, error=str(e))
    return deleted
