"""Subscription lifecycle management.

Handles: order creation (with USDT suffix allocation), payment confirmation,
subscription activation/renewal, expiry/grace transitions, and tier sync to
the User model.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.plans import PLANS, Plan, get_plan
from app.config import settings
from app.models.billing import PaymentOrder, Subscription
from app.models.user import User
from app.utils.logging import get_logger
from app.utils.redis import get_redis

log = get_logger(__name__)

GRACE_DAYS = 2


# ----------------------------------------------------------- suffix allocation
async def allocate_suffix(price_usdt: float) -> int:
    """Pick the lowest free suffix (1-99) for a given price point."""
    r = get_redis()
    key = f"suffix:used:{price_usdt}"
    for suffix in range(1, 100):
        is_member = await r.sismember(key, suffix)
        if not is_member:
            await r.sadd(key, suffix)
            return suffix
    # all taken — extend to 3 digits
    for suffix in range(100, 1000):
        is_member = await r.sismember(key, suffix)
        if not is_member:
            await r.sadd(key, suffix)
            return suffix
    raise RuntimeError("No free suffix available")


async def release_suffix(price_usdt: float, suffix: int) -> None:
    r = get_redis()
    await r.srem(f"suffix:used:{price_usdt}", suffix)


# ----------------------------------------------------------- order creation
async def create_usdt_order(
    db: AsyncSession, user_id: int, plan: Plan, network: str
) -> PaymentOrder:
    """Create a USDT payment order with a unique amount suffix."""
    suffix = await allocate_suffix(plan.price_usdt)
    amount = round(plan.price_usdt + suffix / 100, 2)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.order_expiry_minutes)
    order = PaymentOrder(
        user_id=user_id,
        plan_id=_plan_id(plan.code),
        method=f"usdt_{network}",
        amount=amount,
        suffix=suffix,
        network=network,
        status="pending",
        created_at=now,
        expires_at=expires,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    log.info("order.usdt.created", order_id=order.id, user=user_id, plan=plan.code,
             network=network, amount=amount, suffix=suffix)
    return order


async def create_card2card_order(
    db: AsyncSession, user_id: int, plan: Plan, card_id: int
) -> PaymentOrder:
    """Create a card-to-card payment order assigned to a bank card."""
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.order_expiry_minutes)
    order = PaymentOrder(
        user_id=user_id,
        plan_id=_plan_id(plan.code),
        method="card2card",
        amount=plan.price_irr,
        suffix=0,
        network=None,
        status="pending",
        assigned_card_id=card_id,
        created_at=now,
        expires_at=expires,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    log.info("order.card2card.created", order_id=order.id, user=user_id, plan=plan.code, card=card_id)
    return order


# ----------------------------------------------------------- payment confirmation
async def confirm_order(db: AsyncSession, order_id: int, tx_hash: str | None = None) -> bool:
    """Mark an order as paid and activate/renew the subscription."""
    result = await db.execute(select(PaymentOrder).where(PaymentOrder.id == order_id))
    order = result.scalar_one_or_none()
    if order is None:
        log.warning("order.confirm.not_found", order_id=order_id)
        return False
    if order.status == "paid":
        log.info("order.already_paid", order_id=order_id)
        return True
    order.status = "paid"
    order.confirmed_at = datetime.now(timezone.utc)
    if tx_hash:
        order.tx_hash = tx_hash
    plan = _plan_by_id(order.plan_id)
    if plan is None:
        log.error("order.confirm.plan_missing", order_id=order_id, plan_id=order.plan_id)
        await db.commit()
        return False
    await _activate_subscription(db, order.user_id, plan, order.id)
    # release USDT suffix
    if order.method.startswith("usdt_") and order.suffix:
        await release_suffix(plan.price_usdt, order.suffix)
    await db.commit()
    log.info("order.confirmed", order_id=order_id, user=order.user_id, plan=plan.code)
    return True


async def _activate_subscription(
    db: AsyncSession, user_id: int, plan: Plan, order_id: int
) -> None:
    """Create or renew the user's subscription and sync tier to User."""
    now = datetime.now(timezone.utc)
    # check for existing active subscription
    result = await db.execute(
        select(Subscription)
        .where(Subscription.user_id == user_id)
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    existing = result.scalar_one_or_none()

    if existing and existing.expires_at > now and existing.status in ("active", "grace"):
        # renew: extend from current expiry
        base = max(existing.expires_at, now)
        new_expiry = base + timedelta(days=plan.duration_days)
        existing.expires_at = new_expiry
        existing.grace_until = new_expiry + timedelta(days=GRACE_DAYS)
        existing.status = "active"
        existing.source_order_id = order_id
        sub = existing
    else:
        new_expiry = now + timedelta(days=plan.duration_days)
        sub = Subscription(
            user_id=user_id,
            plan_id=_plan_id(plan.code),
            status="active",
            started_at=now,
            expires_at=new_expiry,
            grace_until=new_expiry + timedelta(days=GRACE_DAYS),
            source_order_id=order_id,
        )
        db.add(sub)

    # sync tier to user
    await db.execute(update(User).where(User.id == user_id).values(tier=plan.code))
    log.info("subscription.activated", user=user_id, plan=plan.code, expires=new_expiry.isoformat())


# ----------------------------------------------------------- expiry processing
async def process_expiries(db: AsyncSession) -> int:
    """Transition expired/grace subscriptions. Returns count changed."""
    now = datetime.now(timezone.utc)
    count = 0
    # active -> grace (past expires_at but within grace)
    result = await db.execute(
        select(Subscription).where(
            Subscription.status == "active",
            Subscription.expires_at < now,
            Subscription.grace_until.is_not(None),
            Subscription.grace_until > now,
        )
    )
    for sub in result.scalars():
        sub.status = "grace"
        count += 1
        log.info("subscription.grace", user=sub.user_id)

    # grace -> expired (past grace_until) -> downgrade user to free
    result = await db.execute(
        select(Subscription).where(
            Subscription.status.in_(["active", "grace"]),
            Subscription.grace_until < now,
        )
    )
    for sub in result.scalars():
        sub.status = "expired"
        await db.execute(update(User).where(User.id == sub.user_id).values(tier="free"))
        count += 1
        log.info("subscription.expired", user=sub.user_id)
    await db.commit()
    return count


# ----------------------------------------------------------- helpers
def _plan_id(code: str) -> int:
    """Return a stable plan_id (1=free, 2=pro, 3=elite)."""
    return {"free": 1, "pro": 2, "elite": 3}.get(code, 1)


def _plan_by_id(plan_id: int) -> Plan | None:
    code = {1: "free", 2: "pro", 3: "elite"}.get(plan_id)
    return get_plan(code) if code else None


async def get_active_subscription(db: AsyncSession, user_id: int) -> Subscription | None:
    result = await db.execute(
        select(Subscription)
        .where(Subscription.user_id == user_id, Subscription.status.in_(["active", "grace"]))
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()
