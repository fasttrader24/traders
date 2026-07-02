"""Telegram alert service.

Subscribes to the `signals.live` Redis pub/sub channel and pushes formatted
signal alerts to:
  1. The admin chat (all signals, for monitoring)
  2. Elite-tier users who linked their Telegram (filtered by their alert_symbols)

Also provides a generic `send_message()` helper for admin notifications
(payment confirmations, system alerts, etc.).

Uses the Telegram Bot API via aiohttp (routed through ProxyRouter so it works
from Iran).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import redis.asyncio as redis

from app.config import settings
from app.utils.logging import get_logger
from app.utils.redis import get_redis

log = get_logger(__name__)

TELEGRAM_API = "https://api.telegram.org"

# Minimum confidence to trigger a Telegram alert (avoid noise)
ALERT_MIN_CONFIDENCE = 65.0


def _format_signal(signal: dict[str, Any]) -> str:
    """Format a signal dict into a Telegram HTML message."""
    side = signal.get("side", "").upper()
    arrow = "🟢 LONG" if side == "LONG" else "🔴 SHORT"
    symbol = signal.get("symbol", "???")
    conf = signal.get("confidence", 0)
    rr = signal.get("risk_reward", 0)
    entry_low = signal.get("entry_low", 0)
    entry_high = signal.get("entry_high", 0)
    sl = signal.get("stop_loss", 0)
    tps = signal.get("take_profits", [])
    strategies = signal.get("strategies", [])
    factors = signal.get("factors", [])

    lines = [
        f"<b>{arrow}  {symbol}</b>",
        f"Confidence: <b>{conf:.1f}%</b>  |  R:R: <b>{rr:.2f}</b>",
        f"Entry: <code>{entry_low} – {entry_high}</code>",
        f"Stop Loss: <code>{sl}</code>",
    ]
    if tps:
        tp_lines = [f"  TP{i+1}: <code>{tp}</code>" for i, tp in enumerate(tps[:3])]
        lines.append("Take Profits:")
        lines.extend(tp_lines)
    if strategies:
        lines.append(f"Strategies: {', '.join(strategies)}")
    if factors:
        lines.append(f"Factors: {', '.join(factors[:5])}")
    return "\n".join(lines)


class TelegramAlerter:
    """Listens for new signals and sends Telegram alerts."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False
        self._session = None
        self._bot_token: str = settings.telegram_bot_token
        self._admin_chat_id: str = settings.telegram_admin_chat_id

    @property
    def enabled(self) -> bool:
        return bool(self._bot_token and self._admin_chat_id)

    async def start(self) -> None:
        if not self.enabled:
            log.warning("telegram.alerter.disabled", reason="missing bot_token or admin_chat_id")
            return
        self._running = True
        self._task = asyncio.create_task(self._run())
        log.info("telegram.alerter.started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._session:
            await self._session.close()
            self._session = None
        log.info("telegram.alerter.stopped")

    async def _run(self) -> None:
        """Subscribe to signals.live and dispatch alerts."""
        r = get_redis()
        pubsub = r.pubsub()
        try:
            await pubsub.subscribe("signals.live")
            async for message in pubsub.listen():
                if not self._running:
                    break
                if message["type"] != "message":
                    continue
                raw = message["data"]
                if isinstance(raw, bytes):
                    raw = raw.decode()
                try:
                    signal = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                try:
                    await self._handle_signal(signal)
                except Exception as e:  # noqa: BLE001
                    log.error("telegram.alert.error", error=str(e))
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.unsubscribe("signals.live")
            await pubsub.close()

    async def _handle_signal(self, signal: dict[str, Any]) -> None:
        confidence = signal.get("confidence", 0)
        if confidence < ALERT_MIN_CONFIDENCE:
            return

        text = _format_signal(signal)
        symbol = signal.get("symbol", "")

        # 1. Admin alert (all qualifying signals)
        await self.send_message(self._admin_chat_id, text)

        # 2. Per-user alerts (Elite tier with telegram_chat_id)
        await self._alert_users(symbol, text)

    async def _alert_users(self, symbol: str, text: str) -> None:
        """Send alert to Elite users who opted in and match the symbol."""
        r = get_redis()
        # user alert subscriptions stored in Redis set: telegram:subscribers
        # each member is JSON: {"chat_id": "...", "symbols": ["BTCUSDT"], "user_id": 123}
        members = await r.smembers("telegram:subscribers")
        if not members:
            return
        for member in members:
            if isinstance(member, bytes):
                member = member.decode()
            try:
                sub = json.loads(member)
            except json.JSONDecodeError:
                continue
            symbols = sub.get("symbols", [])
            # empty symbols list = all symbols
            if symbols and symbol not in symbols:
                continue
            chat_id = sub.get("chat_id")
            if not chat_id:
                continue
            await self.send_message(chat_id, text)

    async def send_message(self, chat_id: str, text: str, parse_mode: str = "HTML") -> bool:
        """Send a message via Telegram Bot API.

        Returns True on success, False on failure.
        """
        if not self._bot_token:
            log.warning("telegram.send.skipped", reason="no bot_token")
            return False
        url = f"{TELEGRAM_API}/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        try:
            session = await self._get_session()
            async with session.post(url, json=payload, timeout=aiohttp_timeout()) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    log.error(
                        "telegram.send.failed",
                        chat_id=chat_id,
                        status=resp.status,
                        body=body[:200],
                    )
                    return False
                return True
        except Exception as e:  # noqa: BLE001
            log.error("telegram.send.error", chat_id=chat_id, error=str(e))
            return False

    async def _get_session(self):
        """Lazily create an aiohttp session routed through the proxy."""
        if self._session is None or self._session.closed:
            from app.proxy.router import proxy_router

            self._session = await proxy_router.aiohttp_session()
        return self._session


def aiohttp_timeout():
    import aiohttp

    return aiohttp.ClientTimeout(total=15)


# Singleton
telegram_alerter = TelegramAlerter()


# ----------------------------------------------------------------- helpers
async def register_telegram_subscriber(
    user_id: int, chat_id: str, symbols: list[str] | None = None
) -> None:
    """Register a user for Telegram signal alerts (stored in Redis)."""
    r = get_redis()
    sub = json.dumps(
        {"user_id": user_id, "chat_id": chat_id, "symbols": symbols or []}
    )
    # remove old entry for this user first
    await unregister_telegram_subscriber(user_id)
    await r.sadd("telegram:subscribers", sub)


async def unregister_telegram_subscriber(user_id: int) -> None:
    """Remove a user's Telegram alert subscription."""
    r = get_redis()
    members = await r.smembers("telegram:subscribers")
    for member in members:
        if isinstance(member, bytes):
            member = member.decode()
        try:
            sub = json.loads(member)
            if sub.get("user_id") == user_id:
                await r.srem("telegram:subscribers", member)
        except json.JSONDecodeError:
            continue


async def send_admin_alert(text: str) -> bool:
    """Convenience: send an admin notification (payments, system events)."""
    if not settings.telegram_admin_chat_id:
        return False
    return await telegram_alerter.send_message(settings.telegram_admin_chat_id, text)
