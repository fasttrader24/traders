"""WebSocket endpoint — client subscribes to channels via JSON commands.

Protocol (client -> server):
  {"action": "subscribe", "channel": "book.BTCUSDT"}
  {"action": "unsubscribe", "channel": "book.BTCUSDT"}
  {"action": "ping"}

Server -> client:
  {"type": "ack", "ok": true, "channel": "..."}
  {"channel": "book.BTCUSDT", "data": {...}, "ts": ...}
  {"type": "pong"}
  {"type": "error", "error": "..."}
"""

from __future__ import annotations

import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.ws.channels import Tier
from app.api.ws.hub import ws_hub
from app.utils.logging import get_logger

log = get_logger(__name__)

router = APIRouter(tags=["ws"])


async def _resolve_tier(user_id: int | None) -> Tier:
    """Resolve the user's subscription tier. Defaults to FREE for anonymous."""
    # TODO: look up active subscription from DB once auth is wired.
    return Tier.FREE


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    # TODO: extract user_id from query token / JWT once auth is wired
    user_id: int | None = None
    tier = await _resolve_tier(user_id)
    client = await ws_hub.connect(websocket, user_id=user_id, tier=tier)
    try:
        await websocket.send_text(json.dumps({"type": "hello", "tier": tier.value}))
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_text(json.dumps({"type": "error", "error": "invalid json"}))
                continue
            action = msg.get("action")
            channel = msg.get("channel")
            if action == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
            elif action == "subscribe" and channel:
                result = await ws_hub.subscribe(client, channel)
                await websocket.send_text(
                    json.dumps({"type": "ack", "ok": result["ok"], "channel": channel,
                                "delayed": result.get("delayed", False),
                                "error": result.get("error", "")})
                )
            elif action == "unsubscribe" and channel:
                await ws_hub.unsubscribe(client, channel)
                await websocket.send_text(json.dumps({"type": "ack", "ok": True, "channel": channel}))
            else:
                await websocket.send_text(json.dumps({"type": "error", "error": "unknown action"}))
    except WebSocketDisconnect:
        log.info("ws.client.disconnected_event", user_id=user_id)
    except Exception as e:  # noqa: BLE001
        log.warning("ws.client.error", error=str(e))
    finally:
        await ws_hub.disconnect(client)
