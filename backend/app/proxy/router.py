"""ProxyRouter — selects the outbound transport (direct / SOCKS5 / V2Ray).

In `auto` mode it tries direct first, then SOCKS5, then V2Ray, with health
checks and failure counting. This makes the platform work both inside Iran
(V2Ray/SOCKS5 required) and outside (direct).
"""

from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass, field
from enum import Enum

import aiohttp

from app.config import settings
from app.proxy.socks import build_socks5_connector, parse_socks5_url, socks5_socket_factory
from app.proxy.v2ray import v2ray_manager
from app.utils.logging import get_logger

log = get_logger(__name__)


class ProxyKind(str, Enum):
    DIRECT = "direct"
    SOCKS5 = "socks5"
    V2RAY = "v2ray"


@dataclass
class _Health:
    kind: ProxyKind
    available: bool = True
    consecutive_failures: int = 0
    last_check_ok: float = 0.0


@dataclass
class ProxyRouter:
    """Routes outbound connections through the best available transport."""

    mode: str = field(default_factory=lambda: settings.proxy_mode)
    _health: dict[ProxyKind, _Health] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _preferred: ProxyKind | None = None

    async def start(self) -> None:
        """Initialise transports. Starts V2Ray if enabled."""
        self._health = {
            ProxyKind.DIRECT: _Health(ProxyKind.DIRECT, available=True),
            ProxyKind.SOCKS5: _Health(ProxyKind.SOCKS5, available=settings.socks5_url is not None),
            ProxyKind.V2RAY: _Health(ProxyKind.V2RAY, available=False),
        }
        if settings.v2ray_enabled:
            ok = await v2ray_manager.start()
            self._health[ProxyKind.V2RAY].available = ok
            if ok:
                self._health[ProxyKind.V2RAY].available = await v2ray_manager.is_healthy()

        # pick initial preferred based on explicit mode
        if self.mode == "direct":
            self._preferred = ProxyKind.DIRECT
        elif self.mode == "socks5":
            self._preferred = ProxyKind.SOCKS5
        elif self.mode == "v2ray":
            self._preferred = ProxyKind.V2RAY
        else:  # auto
            self._preferred = await self._auto_pick()
        log.info("proxy.router.started", mode=self.mode, preferred=self._preferred.value if self._preferred else None)

    async def stop(self) -> None:
        await v2ray_manager.stop()

    # ------------------------------------------------------------------ pick
    async def _auto_pick(self) -> ProxyKind:
        """In auto mode, pick the first healthy transport in priority order:
        direct -> socks5 -> v2ray. Probes each with a quick TCP connect.
        """
        order = [ProxyKind.DIRECT, ProxyKind.SOCKS5, ProxyKind.V2RAY]
        for kind in order:
            if not self._health[kind].available:
                continue
            if await self._probe(kind):
                return kind
        # fallback to direct even if probe failed (last resort)
        return ProxyKind.DIRECT

    async def _probe(self, kind: ProxyKind) -> bool:
        try:
            if kind == ProxyKind.DIRECT:
                # quick DNS+TCP to a reliable host
                await asyncio.get_event_loop().getaddrinfo("api.binance.com", 443, type=socket.SOCK_STREAM)
                return True
            if kind == ProxyKind.SOCKS5:
                cfg = parse_socks5_url(settings.socks5_url or "")
                reader, writer = await asyncio.open_connection(cfg["host"], cfg["port"])
                writer.close()
                await writer.wait_closed()
                return True
            if kind == ProxyKind.V2RAY:
                return await v2ray_manager.is_healthy()
        except OSError as e:
            log.debug("proxy.probe.failed", kind=kind.value, error=str(e))
            return False
        return False

    async def current(self) -> ProxyKind:
        if self._preferred is None:
            await self.start()
        assert self._preferred is not None
        return self._preferred

    # ----------------------------------------------------- failure reporting
    async def report_failure(self, kind: ProxyKind) -> None:
        h = self._health[kind]
        h.consecutive_failures += 1
        if h.consecutive_failures >= settings.proxy_max_failures:
            h.available = False
            log.warning("proxy.transport.degraded", kind=kind.value, failures=h.consecutive_failures)
            if self.mode == "auto" and self._preferred == kind:
                self._preferred = await self._auto_pick()
                log.warning("proxy.transport.switched", new=self._preferred.value)

    async def report_success(self, kind: ProxyKind) -> None:
        h = self._health[kind]
        h.consecutive_failures = 0
        h.available = True

    # --------------------------------------------------------- aiohttp client
    async def aiohttp_session(self, **kwargs) -> aiohttp.ClientSession:
        """Build an aiohttp ClientSession routed through the current transport."""
        kind = await self.current()
        connector: aiohttp.BaseConnector
        if kind == ProxyKind.SOCKS5 and settings.socks5_url:
            connector = await build_socks5_connector(settings.socks5_url)
        elif kind == ProxyKind.V2RAY:
            connector = await build_socks5_connector(v2ray_manager.local_socks5_url)
        else:
            connector = aiohttp.TCPConnector(ssl=True)
        timeout = aiohttp.ClientTimeout(total=kwargs.pop("timeout", 30))
        return aiohttp.ClientSession(connector=connector, timeout=timeout, **kwargs)

    # ----------------------------------------------------- websocket socket
    async def ws_socket_factory(self):
        """Return an async socket factory for `websockets.connect(sock=...)`.

        Returns None for direct mode (websockets uses its own default).
        """
        kind = await self.current()
        if kind == ProxyKind.SOCKS5 and settings.socks5_url:
            return await socks5_socket_factory(settings.socks5_url)
        if kind == ProxyKind.V2RAY:
            return await socks5_socket_factory(v2ray_manager.local_socks5_url)
        return None


proxy_router = ProxyRouter()
