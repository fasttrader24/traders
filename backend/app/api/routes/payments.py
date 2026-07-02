"""Payments REST routes — USDT (TRC20+BEP20), card-to-card, admin verify.

User-facing:
  - POST /payments/usdt/create        — create USDT order (returns wallet + amount)
  - POST /payments/card2card/create   — create card-to-card order (returns bank card)
  - POST /payments/card2card/{id}/receipt — upload receipt
  - GET  /payments/orders             — list user's orders
  - GET  /payments/plans              — list available plans

Admin:
  - GET  /payments/admin/pending      — list pending card2card reviews
  - POST /payments/admin/{id}/verify  — approve/reject receipt
  - GET  /payments/admin/cards         — list bank cards
  - POST /payments/admin/cards         — add bank card
  - PATCH /payments/admin/cards/{id}   — toggle card active
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user, require_admin
from app.billing.card2card import (
    admin_verify_receipt,
    create_card2card_payment,
    list_cards,
    list_pending_reviews,
    toggle_card,
    upload_receipt,
    add_card,
)
from app.billing.plans import list_plans
from app.billing.subscriptions import create_usdt_order, get_active_subscription
from app.config import settings
from app.models.billing import PaymentOrder
from app.models.database import get_db
from app.models.user import User

router = APIRouter(prefix="/payments", tags=["payments"])


# ----------------------------------------------------------------- schemas
class UsdtOrderRequest(BaseModel):
    plan_code: str  # "pro" | "elite"
    network: str  # "tron" | "bsc"


class Card2CardRequest(BaseModel):
    plan_code: str


class VerifyRequest(BaseModel):
    approve: bool
    reason: str | None = None


class AddCardRequest(BaseModel):
    bank_name: str
    card_number: str
    holder_name: str
    daily_limit_irr: int = 50_000_000


# ----------------------------------------------------------------- plans
@router.get("/plans")
async def get_plans() -> dict:
    """List available subscription plans."""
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


# ----------------------------------------------------------------- USDT
@router.post("/usdt/create")
async def create_usdt_payment(
    req: UsdtOrderRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Create a USDT payment order. Returns the deposit wallet + exact amount to transfer."""
    from app.billing.plans import get_plan
    plan = get_plan(req.plan_code)
    if plan is None or not plan.is_paid:
        raise HTTPException(status_code=400, detail="Invalid or free plan")
    if req.network not in ("tron", "bsc"):
        raise HTTPException(status_code=400, detail="Network must be 'tron' or 'bsc'")

    order = await create_usdt_order(db, user.id, plan, req.network)

    if req.network == "tron":
        wallet = settings.usdt_trc20_wallet
        contract = settings.usdt_trc20_contract
    else:
        wallet = settings.usdt_bep20_wallet
        contract = settings.usdt_bep20_contract

    return {
        "order_id": order.id,
        "network": req.network,
        "wallet_address": wallet,
        "contract_address": contract,
        "amount": float(order.amount),
        "suffix": order.suffix,
        "expires_at": order.expires_at.isoformat(),
        "note": f"Transfer exactly {order.amount} USDT on {req.network.upper()} network. Amount includes a unique suffix for matching.",
    }


# ----------------------------------------------------------------- card2card
@router.post("/card2card/create")
async def create_card2card(
    req: Card2CardRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Create a card-to-card order. Returns bank card details for Rial transfer."""
    from app.billing.plans import get_plan
    plan = get_plan(req.plan_code)
    if plan is None or not plan.is_paid:
        raise HTTPException(status_code=400, detail="Invalid or free plan")
    result = await create_card2card_payment(db, user.id, plan)
    if "error" in result:
        raise HTTPException(status_code=503, detail=result)
    return result


@router.post("/card2card/{order_id}/receipt")
async def upload_receipt_route(
    order_id: int,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
) -> dict:
    """Upload a receipt image for a card-to-card order."""
    content = await file.read()
    result = await upload_receipt(db, order_id, user.id, file.filename or "receipt.jpg", content)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result)
    return result


# ----------------------------------------------------------------- orders
@router.get("/orders")
async def list_orders(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """List the current user's payment orders."""
    result = await db.execute(
        select(PaymentOrder)
        .where(PaymentOrder.user_id == user.id)
        .order_by(PaymentOrder.created_at.desc())
        .limit(50)
    )
    return {
        "orders": [
            {
                "id": o.id,
                "method": o.method,
                "amount": float(o.amount),
                "status": o.status,
                "created_at": o.created_at.isoformat() if o.created_at else None,
                "expires_at": o.expires_at.isoformat() if o.expires_at else None,
                "confirmed_at": o.confirmed_at.isoformat() if o.confirmed_at else None,
                "tx_hash": o.tx_hash,
            }
            for o in result.scalars()
        ]
    }


# ----------------------------------------------------------------- admin
@router.get("/admin/pending")
async def admin_pending(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """List card-to-card orders awaiting admin review."""
    orders = await list_pending_reviews(db)
    return {"orders": orders, "count": len(orders)}


@router.post("/admin/{order_id}/verify")
async def admin_verify(
    order_id: int,
    req: VerifyRequest,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Approve or reject a card-to-card receipt."""
    result = await admin_verify_receipt(db, order_id, req.approve, req.reason)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result)
    return result


@router.get("/admin/cards")
async def admin_list_cards(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    active_only: bool = False,
) -> dict:
    cards = await list_cards(db, active_only=active_only)
    return {
        "cards": [
            {
                "id": c.id,
                "bank_name": c.bank_name,
                "card_number": c.card_number,
                "holder_name": c.holder_name,
                "active": c.active,
                "daily_limit_irr": c.daily_limit_irr,
                "used_today_irr": c.used_today_irr,
            }
            for c in cards
        ]
    }


@router.post("/admin/cards", status_code=status.HTTP_201_CREATED)
async def admin_add_card(
    req: AddCardRequest,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    card = await add_card(db, req.bank_name, req.card_number, req.holder_name, req.daily_limit_irr)
    return {"id": card.id, "bank_name": card.bank_name, "card_number": card.card_number}


@router.patch("/admin/cards/{card_id}")
async def admin_toggle_card(
    card_id: int,
    active: bool,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    return await toggle_card(db, card_id, active)
