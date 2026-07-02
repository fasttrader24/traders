"""Async HTTP fetcher using urllib (works where aiohttp times out).

On some networks aiohttp's connection handling fails (SSL handshake / DNS
resolution timeouts) while the stdlib ``urllib.request`` works fine.
This module provides a drop-in async wrapper that runs ``urllib`` in a
thread, so it can be used from async code without blocking the event loop.
"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import Any


async def fetch_json(
    url: str,
    *,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> Any:
    """Fetch a URL and return parsed JSON.

    Uses ``urllib.request`` under the hood (via ``asyncio.to_thread``)
    so it works on networks where ``aiohttp`` times out.

    Raises ``TimeoutError`` if the request exceeds ``timeout`` seconds.
    Raises ``urllib.error.HTTPError`` for non-2xx responses.
    """
    hdrs = {"User-Agent": "ScalpSignal/1.0", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)

    def _do_fetch() -> Any:
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw)

    return await asyncio.to_thread(_do_fetch)


async def fetch_json_safe(
    url: str,
    *,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> tuple[Any | None, str]:
    """Like ``fetch_json`` but never raises — returns ``(data, error)``.

    On success: ``(parsed_json, "")``
    On failure: ``(None, error_message)``
    """
    try:
        data = await fetch_json(url, timeout=timeout, headers=headers)
        return data, ""
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
