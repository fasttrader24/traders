"""WebSocket Hub.

Manages connected clients, their channel subscriptions, and fans out Redis
pub/sub messages to the right clients with tier-based gating and backpressure.

Phase 4 performance improvements:
  - Frame coalescing: for high-frequency channels (book, trades), stale queued
    frames are replaced with the latest, so clients always see the newest state
    instead of processing a backlog of outdated snapshots.
  - Drop counters: track dropped frames per client for monitoring.
  - Coalescing channels: book.* and trades.* are coalesced (latest-wins);
    all other channels use FIFO queue.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

import redis.asyncio as redis

from app.api.ws.channels import ChannelAccess, Tier, check_channel, symbol_limit
from app.config import settings
from app.utils.logging import get_logger
from app.utils.redis import get_redis

log = get_logger(__name__)

FREE_DELAY_S = 60  # free-tier signals/feeds delayed by 60s

# Channels where only the latest frame matters (coalesce = replace stale)
COALESCE_PREFIXES = ("book.", "trades.", "metrics.")


@dataclass(eq=False)
class Client:
    ws: object  # starlette/websockets WebSocket
    user_id: int | None
    tier: Tier
    subscriptions: set[str] = field(default_factory=set)
    send_queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=settings.ws_max_queue))
    _sender_task: asyncio.Task | None = None
    # performance counters
    frames_sent: int = 0
    frames_dropped: int = 0
    frames_coalesced: int = 0
    connected_at: float = field(default_factory=lambda: time.time())

    def _is_coalesce_channel(self, channel: str) -> bool:
        return any(channel.startswith(p) for p in COALESCE_PREFIXES)

    async def enqueue(self, channel: str, payload: dict) -> bool:
        """Try to enqueue a message; drop or coalesce if queue full.

        For coalesce channels (book, trades), if the queue is full we scan
        for an existing frame with the same channel and replace it (latest
        wins). For other channels, we drop the new frame.
        """
        msg = {"channel": channel, "data": payload, "ts": int(time.time() * 1000)}
        try:
            self.send_queue.put_nowait(msg)
            return True
        except asyncio.QueueFull:
            # try coalescing: replace a stale frame of the same channel
            if self._is_coalesce_channel(channel):
                replaced = self._try_replace(channel, msg)
                if replaced:
                    self.frames_coalesced += 1
                    return True
            self.frames_dropped += 1
            return False

    def _try_replace(self, channel: str, new_msg: dict) -> bool:
        """Replace a queued frame with the same channel with the new one.

        Since asyncio.Queue doesn't support random access, we drain and
        re-enqueue. This is O(n) but only triggered under backpressure.
        """
        items = []
        found = False
        while not self.send_queue.empty():
            try:
                item = self.send_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if item.get("channel") == channel and not found:
                # replace this one
                items.append(new_msg)
                found = True
            else:
                items.append(item)
        # re-enqueue all
        for item in items:
            try:
                self.send_queue.put_nowait(item)
            except asyncio.QueueFull:
                break
        return found


class WSHub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()
        self._pubsub_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._pubsub_task is None:
            self._pubsub_task = asyncio.create_task(self._pubsub_loop())
        log.info("ws.hub.started")

    async def stop(self) -> None:
        if self._pubsub_task:
            self._pubsub_task.cancel()
            await asyncio.gather(self._pubsub_task, return_exceptions=True)
            self._pubsub_task = None

    # ------------------------------------------------------- client lifecycle
    async def connect(self, ws, user_id: int | None, tier: Tier) -> Client:
        client = Client(ws=ws, user_id=user_id, tier=tier)
        client._sender_task = asyncio.create_task(self._sender(client))
        async with self._lock:
            self.clients.add(client)
        log.info("ws.client.connected", user_id=user_id, tier=tier.value, total=len(self.clients))
        return client

    async def disconnect(self, client: Client) -> None:
        async with self._lock:
            self.clients.discard(client)
        if client._sender_task:
            client._sender_task.cancel()
            await asyncio.gather(client._sender_task, return_exceptions=True)
        log.info("ws.client.disconnected", total=len(self.clients))

    # ------------------------------------------------------- subscribe/unsub
    async def subscribe(self, client: Client, channel: str) -> dict:
        access: ChannelAccess = check_channel(channel, client.tier)
        if not access.allowed:
            return {"ok": False, "error": access.reason}
        # enforce symbol limit for free/pro
        if "." in channel:
            symbol = channel.rsplit(".", 1)[-1]
            symbols_used = {c.rsplit(".", 1)[-1] for c in client.subscriptions if "." in c}
            if symbol not in symbols_used and len(symbols_used) >= symbol_limit(client.tier):
                return {"ok": False, "error": f"Symbol limit reached for {client.tier.value} tier"}
        client.subscriptions.add(channel)
        return {"ok": True, "channel": channel, "delayed": access.delayed}

    async def unsubscribe(self, client: Client, channel: str) -> dict:
        client.subscriptions.discard(channel)
        return {"ok": True, "channel": channel}

    # ------------------------------------------------------- sender (per client)
    async def _sender(self, client: Client) -> None:
        try:
            while True:
                msg = await client.send_queue.get()
                await client.ws.send_text(json.dumps(msg, separators=(",", ":")))
                client.frames_sent += 1
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001
            log.debug("ws.sender.closed", error=str(e))

    # ------------------------------------------------------- redis pubsub fan-out
    async def _pubsub_loop(self) -> None:
        r = get_redis()
        pubsub = r.pubsub()
        # subscribe to all md.*, signals.*, and analytics channels via pattern
        patterns = [
            "md.*",
            "signals.*",
            "footprint.*",
            "absorption.*",
            "sweep.*",
            "orderblocks.*",
            "liquidity.*",
            "volumeprofile.*",
            "heatmap.*",
            "indicators.*",
            "liquidations.*",
            "liquidation.cascade.*",
            "screener.*",
            "papertrade.*",
        ]
        await pubsub.psubscribe(*patterns)
        log.info("ws.hub.pubsub.listening", patterns=patterns)
        try:
            async for message in pubsub.listen():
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
                await self._fanout(channel, payload)
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.punsubscribe(*patterns)
            await pubsub.close()

    async def _fanout(self, redis_channel: str, payload: dict) -> None:
        # map redis channel (md.BTCUSDT.book) -> client channel (book.BTCUSDT)
        client_channel = self._redis_to_client_channel(redis_channel)
        if client_channel is None:
            return
        # free-tier delay handling
        now = time.time()
        msg_ts = payload.get("ts", 0) / 1000 if isinstance(payload.get("ts"), (int, float)) else now
        for client in list(self.clients):
            if client_channel not in client.subscriptions:
                continue
            access = check_channel(client_channel, client.tier)
            if access.delayed and (now - msg_ts) < FREE_DELAY_S:
                continue  # skip, too fresh for free tier
            await client.enqueue(client_channel, payload)


    def get_stats(self) -> dict:
        """Return hub performance statistics for monitoring."""
        total_sent = 0
        total_dropped = 0
        total_coalesced = 0
        tier_counts: dict[str, int] = {}
        for c in self.clients:
            total_sent += c.frames_sent
            total_dropped += c.frames_dropped
            total_coalesced += c.frames_coalesced
            tier_counts[c.tier.value] = tier_counts.get(c.tier.value, 0) + 1
        return {
            "connected_clients": len(self.clients),
            "by_tier": tier_counts,
            "frames_sent": total_sent,
            "frames_dropped": total_dropped,
            "frames_coalesced": total_coalesced,
            "drop_rate": round(total_dropped / max(total_sent + total_dropped, 1) * 100, 2),
        }

    def get_active_symbols(self) -> set[str]:
        """Return the set of symbols that at least one client is subscribed to.

        Used by the ScreenerEngine to know which symbols need per-symbol
        orderbook/metrics/kline/trade data published to Redis.
        """
        symbols: set[str] = set()
        for client in self.clients:
            for channel in client.subscriptions:
                if "." in channel:
                    # channel format: book.BTCUSDT, trades.ETHUSDT, etc.
                    parts = channel.rsplit(".", 1)
                    if len(parts) == 2:
                        symbols.add(parts[1])
        return symbols

    @staticmethod
    def _redis_to_client_channel(redis_channel: str) -> str | None:
        # md.{symbol}.book -> book.{symbol}
        # md.{symbol}.trades -> trades.{symbol}
        # md.{symbol}.kline -> kline.{symbol}
        # md.{symbol}.metrics -> metrics.{symbol}
        # signals.live -> signals.realtime
        # footprint.{symbol} -> footprint.{symbol} (passthrough)
        # liquidations.{symbol} -> liquidations.{symbol} (passthrough)
        if redis_channel.startswith("md."):
            parts = redis_channel.split(".")
            if len(parts) >= 3:
                symbol = parts[1]
                feed = parts[2]
                return f"{feed}.{symbol}"
        if redis_channel == "signals.live":
            return "signals.realtime"
        if redis_channel == "signals.delayed":
            return "signals"
        # analytics channels pass through directly (footprint.BTCUSDT, etc.)
        for prefix in (
            "footprint.", "absorption.", "sweep.", "orderblocks.",
            "liquidity.", "volumeprofile.", "heatmap.", "indicators.",
            "liquidations.", "liquidation.cascade.",
            "screener.", "papertrade.",
        ):
            if redis_channel.startswith(prefix):
                return redis_channel
        return None


ws_hub = WSHub()
