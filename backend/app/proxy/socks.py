"""SOCKS5 proxy connector for aiohttp and websockets.

Builds an `aiohttp.TCPConnector` (or a raw socket factory) that tunnels through
a SOCKS5 proxy. Used by both REST and WebSocket exchange connectors.
"""

from __future__ import annotations

from urllib.parse import urlparse

import aiohttp
from aiohttp import TCPConnector

from app.utils.logging import get_logger

log = get_logger(__name__)


def parse_socks5_url(url: str) -> dict:
    """Parse a socks5://[user:pass@]host:port URL into a dict."""
    p = urlparse(url)
    if p.scheme not in ("socks5", "socks5h"):
        raise ValueError(f"Not a socks5 url: {url}")
    return {
        "host": p.hostname or "127.0.0.1",
        "port": p.port or 1080,
        "username": p.username,
        "password": p.password,
        "rdns": p.scheme == "socks5h",
    }


async def build_socks5_connector(socks5_url: str) -> TCPConnector:
    """Create an aiohttp TCPConnector that routes through a SOCKS5 proxy.

    Uses `aiosocks` to wrap the connection. Returns a connector usable by
    `aiohttp.ClientSession`.
    """
    from aiosocks.connector import ProxyConnector

    cfg = parse_socks5_url(socks5_url)
    log.info("proxy.socks5.build", host=cfg["host"], port=cfg["port"], rdns=cfg["rdns"])

    proxy = aiohttp.ProxyInfo(
        proxy_type=aiosocks.Socks5 if not cfg["rdns"] else aiohttp.Socks5,
        host=cfg["host"],
        port=cfg["port"],
        username=cfg["username"],
        password=cfg["password"],
        rdns=cfg["rdns"],
    )
    # aiosocks provides a ProxyConnector compatible with aiohttp
    return ProxyConnector(proxy).connector


async def socks5_socket_factory(socks5_url: str):
    """Return an async callable that creates a connected, SOCKS5-tunnelled socket.

    The returned factory is suitable for `websockets.connect(sock=...)`.
    """
    import socket as _socket

    from aiosocks.asyncio import open_connection as aiosocks_open

    cfg = parse_socks5_url(socks5_url)

    async def _factory(host: str, port: int, **kwargs):
        log.debug("proxy.socks5.connect", target=f"{host}:{port}", proxy=f"{cfg['host']}:{cfg['port']}")
        reader, writer = await aiosocks_open(
            proxy=(cfg["host"], cfg["port"]),
            proxy_auth=(cfg["username"], cfg["password"]) if cfg["username"] else None,
            dest=(host, port),
            **kwargs,
        )
        # websockets expects a socket-like object; wrap the stream writer
        sock = writer.get_extra_info("socket")
        return sock

    return _factory
