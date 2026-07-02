"""Telegram alert management routes.

Elite-tier users can link their Telegram chat ID and configure which symbols
they want alerts for. Admin can send broadcast messages.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.telegram import (
    register_telegram_subscriber,
    send_admin_alert,
    telegram_alerter,
    unregister_telegram_subscriber,
)
from app.auth.deps import get_current_user, require_admin, require_tier
from app.models.database import get_db
from app.models.user import User

router = APIRouter(prefix="/alerts", tags=["alerts"])


# ----------------------------------------------------------------- schemas
class TelegramLinkRequest(BaseModel):
    chat_id: str = Field(..., description="Telegram chat ID from @userinfobot")
    symbols: list[str] = Field(
        default_factory=list,
        description="Symbols to alert on (empty = all symbols)",
    )


class TelegramUnlinkRequest(BaseModel):
    pass


class BroadcastRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4096)


# ----------------------------------------------------------------- routes
@router.get("/telegram/status")
async def get_telegram_status(
    user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """Check if the user has Telegram alerts configured."""
    return {
        "linked": bool(user.telegram_chat_id),
        "chat_id": user.telegram_chat_id,
        "alert_symbols": user.alert_symbols.split(",") if user.alert_symbols else [],
        "bot_configured": telegram_alerter.enabled,
    }


@router.post("/telegram/link")
async def link_telegram(
    req: TelegramLinkRequest,
    user: Annotated[User, Depends(require_tier("elite"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Link a Telegram chat ID for signal alerts (Elite tier only)."""
    user.telegram_chat_id = req.chat_id
    symbols_str = ",".join(s.upper() for s in req.symbols)
    user.alert_symbols = symbols_str
    await db.commit()

    # register in Redis for the alerter to pick up
    await register_telegram_subscriber(user.id, req.chat_id, [s.upper() for s in req.symbols])

    # send a test message
    await telegram_alerter.send_message(
        req.chat_id,
        "✅ <b>ScalpSignal Telegram alerts activated!</b>\n"
        f"You will receive signal alerts for: {symbols_str or 'all symbols'}",
    )

    return {"status": "linked", "chat_id": req.chat_id, "symbols": req.symbols}


@router.post("/telegram/unlink")
async def unlink_telegram(
    user: Annotated[User, Depends(require_tier("elite"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Remove Telegram alert subscription."""
    user.telegram_chat_id = None
    user.alert_symbols = ""
    await db.commit()
    await unregister_telegram_subscriber(user.id)
    return {"status": "unlinked"}


@router.post("/telegram/test")
async def test_telegram_alert(
    user: Annotated[User, Depends(require_tier("elite"))],
) -> dict:
    """Send a test alert to verify the Telegram link works."""
    if not user.telegram_chat_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Telegram not linked. Call /alerts/telegram/link first.",
        )
    ok = await telegram_alerter.send_message(
        user.telegram_chat_id,
        "🧪 <b>Test alert from ScalpSignal</b>\nYour Telegram alerts are working correctly.",
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to send test message. Check bot token and chat ID.",
        )
    return {"status": "sent"}


@router.post("/admin/broadcast")
async def admin_broadcast(
    req: BroadcastRequest,
    admin: Annotated[User, Depends(require_admin)],
) -> dict:
    """Admin: broadcast a message to the admin Telegram chat."""
    ok = await send_admin_alert(req.message)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to send. Telegram bot may not be configured.",
        )
    return {"status": "sent"}
