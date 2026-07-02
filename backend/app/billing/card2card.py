"""Card-to-card payment logic — card assignment, receipt handling, admin verify.

Admin manages a pool of bank cards (bank name, card number, holder name).
Users pick a card, transfer Rial, upload a receipt. Admin verifies -> subscription
activated. Card load is balanced to avoid bank fraud flags.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.plans import Plan
from app.billing.subscriptions import confirm_order, create_card2card_order
from app.models.billing import BankCard, PaymentOrder
from app.utils.logging import get_logger

log = get_logger(__name__)

RECEIPT_DIR = os.path.join("data", "receipts")
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".pdf"}
MAX_RECEIPT_BYTES = 5 * 1024 * 1024  # 5MB


async def pick_card(db: AsyncSession, amount_irr: int) -> BankCard | None:
    """Pick the least-loaded active card that can accept this amount."""
    result = await db.execute(
        select(BankCard)
        .where(BankCard.active.is_(True))
        .order_by(BankCard.used_today_irr.asc())
    )
    cards = result.scalars().all()
    for card in cards:
        if card.used_today_irr + amount_irr <= card.daily_limit_irr:
            return card
    return None


async def create_card2card_payment(
    db: AsyncSession, user_id: int, plan: Plan
) -> dict:
    """Create a card-to-card order and assign a bank card."""
    card = await pick_card(db, plan.price_irr)
    if card is None:
        return {"error": "all_cards_busy", "message": "All bank cards are at daily limit. Try again shortly."}
    order = await create_card2card_order(db, user_id, plan, card.id)
    # reserve the load
    await db.execute(
        update(BankCard)
        .where(BankCard.id == card.id)
        .values(used_today_irr=BankCard.used_today_irr + plan.price_irr)
    )
    await db.commit()
    return {
        "order_id": order.id,
        "amount_irr": plan.price_irr,
        "card": {
            "bank_name": card.bank_name,
            "card_number": card.card_number,
            "holder_name": card.holder_name,
        },
        "expires_at": order.expires_at.isoformat(),
    }


async def upload_receipt(db: AsyncSession, order_id: int, user_id: int, filename: str, content: bytes) -> dict:
    """Save the receipt file and mark the order as pending_review."""
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return {"error": "invalid_file_type", "allowed": list(ALLOWED_EXTENSIONS)}
    if len(content) > MAX_RECEIPT_BYTES:
        return {"error": "file_too_large", "max_mb": MAX_RECEIPT_BYTES // (1024 * 1024)}

    result = await db.execute(
        select(PaymentOrder).where(
            PaymentOrder.id == order_id,
            PaymentOrder.user_id == user_id,
            PaymentOrder.method == "card2card",
        )
    )
    order = result.scalar_one_or_none()
    if order is None:
        return {"error": "order_not_found"}
    if order.status not in ("pending",):
        return {"error": "order_not_pending", "status": order.status}

    os.makedirs(RECEIPT_DIR, exist_ok=True)
    saved_name = f"{order_id}_{uuid.uuid4().hex[:8]}{ext}"
    saved_path = os.path.join(RECEIPT_DIR, saved_name)
    with open(saved_path, "wb") as f:
        f.write(content)

    order.receipt_path = saved_path
    order.status = "pending_review"
    await db.commit()
    log.info("receipt.uploaded", order_id=order_id, path=saved_path)
    return {"order_id": order_id, "status": "pending_review", "receipt_path": saved_path}


async def admin_verify_receipt(
    db: AsyncSession, order_id: int, approve: bool, reason: str | None = None
) -> dict:
    """Admin approves or rejects a card-to-card receipt."""
    result = await db.execute(
        select(PaymentOrder).where(
            PaymentOrder.id == order_id,
            PaymentOrder.method == "card2card",
            PaymentOrder.status == "pending_review",
        )
    )
    order = result.scalar_one_or_none()
    if order is None:
        return {"error": "order_not_found_or_not_pending_review"}

    if approve:
        await confirm_order(db, order_id)
        return {"order_id": order_id, "status": "paid", "message": "Subscription activated"}
    else:
        order.status = "rejected"
        # release the reserved card load
        if order.assigned_card_id:
            plan = _plan_by_order(order)
            if plan:
                await db.execute(
                    update(BankCard)
                    .where(BankCard.id == order.assigned_card_id)
                    .values(used_today_irr=BankCard.used_today_irr - plan.price_irr)
                )
        await db.commit()
        log.info("receipt.rejected", order_id=order_id, reason=reason)
        return {"order_id": order_id, "status": "rejected", "reason": reason}


async def list_pending_reviews(db: AsyncSession) -> list[dict]:
    """List all card-to-card orders awaiting admin review."""
    result = await db.execute(
        select(PaymentOrder, BankCard)
        .join(BankCard, PaymentOrder.assigned_card_id == BankCard.id, isouter=True)
        .where(PaymentOrder.status == "pending_review")
        .order_by(PaymentOrder.created_at.asc())
    )
    orders = []
    for order, card in result.all():
        orders.append({
            "order_id": order.id,
            "user_id": order.user_id,
            "amount_irr": int(order.amount),
            "receipt_path": order.receipt_path,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "card": {
                "bank_name": card.bank_name if card else None,
                "card_number": card.card_number if card else None,
                "holder_name": card.holder_name if card else None,
            } if card else None,
        })
    return orders


# ----------------------------------------------------------- card CRUD (admin)
async def add_card(db: AsyncSession, bank_name: str, card_number: str, holder_name: str,
                   daily_limit_irr: int = 50_000_000) -> BankCard:
    card = BankCard(
        bank_name=bank_name,
        card_number=card_number,
        holder_name=holder_name,
        daily_limit_irr=daily_limit_irr,
    )
    db.add(card)
    await db.commit()
    await db.refresh(card)
    return card


async def list_cards(db: AsyncSession, active_only: bool = False) -> list[BankCard]:
    query = select(BankCard).order_by(BankCard.created_at.asc())
    if active_only:
        query = query.where(BankCard.active.is_(True))
    result = await db.execute(query)
    return list(result.scalars().all())


async def toggle_card(db: AsyncSession, card_id: int, active: bool) -> dict:
    await db.execute(update(BankCard).where(BankCard.id == card_id).values(active=active))
    await db.commit()
    return {"card_id": card_id, "active": active}


async def reset_daily_usage(db: AsyncSession) -> int:
    """Reset used_today_irr for all cards (called by daily cron)."""
    result = await db.execute(
        update(BankCard).values(used_today_irr=0)
    )
    await db.commit()
    return result.rowcount


def _plan_by_order(order: PaymentOrder) -> Plan | None:
    from app.billing.plans import get_plan
    code = {1: "free", 2: "pro", 3: "elite"}.get(order.plan_id)
    return get_plan(code) if code else None
