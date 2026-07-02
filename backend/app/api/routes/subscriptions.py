"""Subscriptions REST routes — current plan, status, upgrade info."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user
from app.billing.plans import get_plan
from app.billing.subscriptions import get_active_subscription
from app.models.database import get_db
from app.models.user import User

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])


@router.get("/current")
async def current_subscription(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Get the user's current subscription status and plan details."""
    sub = await get_active_subscription(db, user.id)
    plan = get_plan(user.tier)
    if sub is None:
        return {
            "tier": user.tier,
            "plan": plan.code if plan else "free",
            "status": "free",
            "active": False,
            "expires_at": None,
            "grace_until": None,
            "features": plan.features if plan else {},
        }
    return {
        "tier": user.tier,
        "plan": plan.code if plan else "free",
        "status": sub.status,
        "active": sub.status in ("active", "grace"),
        "started_at": sub.started_at.isoformat() if sub.started_at else None,
        "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
        "grace_until": sub.grace_until.isoformat() if sub.grace_until else None,
        "features": plan.features if plan else {},
    }


@router.get("/plans")
async def subscription_plans() -> dict:
    """List available subscription plans with pricing."""
    from app.billing.plans import list_plans
    return {
        "plans": [
            {
                "code": p.code,
                "name": p.name,
                "price_usdt": p.price_usdt,
                "price_irr": p.price_irr,
                "duration_days": p.duration_days,
                "features": p.features,
            }
            for p in list_plans()
        ]
    }
