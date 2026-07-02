"""V2Ray / Xray proxy wrapper.

Manages a local Xray-core process that exposes a SOCKS5 inbound (default
127.0.0.1:10808). The backend's outbound connections route through this local
SOCKS5 port, which Xray then tunnels to the configured remote proxy server
(VMess/VLESS/Trojan/Shadowsocks).

This lets the platform work from Iran where direct exchange access is often
blocked — the operator configures their own V2Ray server details in the Xray
config, and the backend transparently uses it.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

from app.config import settings
from app.utils.logging import get_logger

log = get_logger(__name__)

# Default Xray config template. The operator replaces the outbound `settings`
# with their own VMess/VLESS/Trojan/Shadowsocks server details, or mounts a
# complete config.json at v2ray_config_path.
DEFAULT_CONFIG_TEMPLATE = """{
  "log": { "loglevel": "warning" },
  "inbounds": [
    {
      "tag": "socks-in",
      "port": 10808,
      "listen": "127.0.0.1",
      "protocol": "socks",
      "settings": { "auth": "noauth", "udp": true }
    },
    {
      "tag": "http-in",
      "port": 10809,
      "listen": "127.0.0.1",
      "protocol": "http",
      "settings": {}
    }
  ],
  "outbounds": [
    {
      "tag": "proxy",
      "protocol": "vmess",
      "settings": {
        "vnext": [
          {
            "address": "YOUR_SERVER_ADDRESS",
            "port": 443,
            "users": [
              {
                "id": "YOUR_UUID",
                "alterId": 0,
                "security": "auto"
              }
            ]
          }
        ]
      },
      "streamSettings": {
        "network": "ws",
        "security": "tls",
        "wsSettings": { "path": "/YOUR_PATH" }
      }
    },
    { "tag": "direct", "protocol": "freedom", "settings": {} }
  ],
  "routing": {
    "rules": [
      { "type": "field", "ip": ["geoip:private"], "outboundTag": "direct" }
    ]
  }
}
"""


class V2RayManager:
    """Manages the lifecycle of a local Xray-core process."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._started = False

    @property
    def local_socks5_url(self) -> str:
        return settings.v2ray_inbound

    def ensure_config(self) -> Path:
        """Ensure an Xray config exists; write the template if missing."""
        cfg_path = Path(settings.v2ray_config_path)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        if not cfg_path.exists():
            cfg_path.write_text(DEFAULT_CONFIG_TEMPLATE, encoding="utf-8")
            log.warning("v2ray.config.template_written", path=str(cfg_path))
            log.warning(
                "v2ray.config.needs_edit",
                msg="Edit the outbound 'proxy' section with your VMess/VLESS/Trojan server details.",
            )
        return cfg_path

    async def start(self) -> bool:
        """Start the Xray process if enabled and not already running.

        Returns True if Xray is running (or was already). Returns False if
        disabled or the binary is missing — callers should then fall back.
        """
        if not settings.v2ray_enabled:
            log.info("v2ray.disabled")
            return False

        async with self._lock:
            if self._started and self._proc and self._proc.returncode is None:
                return True

            binary = shutil.which("xray") or shutil.which("v2ray")
            if not binary:
                log.error("v2ray.binary_missing", hint="Install xray-core and ensure it is on PATH")
                return False

            cfg_path = self.ensure_config()
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    binary,
                    "-c",
                    str(cfg_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={**os.environ},
                )
                self._started = True
                log.info("v2ray.started", binary=binary, pid=self._proc.pid, config=str(cfg_path))
                # give it a moment to bind the inbound port
                await asyncio.sleep(1.0)
                return self._proc.returncode is None
            except Exception as e:  # noqa: BLE001
                log.error("v2ray.start_failed", error=str(e))
                self._started = False
                return False

    async def stop(self) -> None:
        async with self._lock:
            if self._proc and self._proc.returncode is None:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    self._proc.kill()
                log.info("v2ray.stopped", pid=self._proc.pid)
            self._proc = None
            self._started = False

    async def is_healthy(self) -> bool:
        """Check the local SOCKS5 inbound is accepting connections."""
        if not self._proc or self._proc.returncode is not None:
            return False
        from app.proxy.socks import parse_socks5_url

        cfg = parse_socks5_url(settings.v2ray_inbound)
        try:
            reader, writer = await asyncio.open_connection(cfg["host"], cfg["port"])
            writer.close()
            await writer.wait_closed()
            return True
        except OSError:
            return False


v2ray_manager = V2RayManager()
