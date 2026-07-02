"""Admin dashboard routes — users, revenue, signal win-rate analytics.

All endpoints require admin authentication. Provides aggregate metrics
for the admin panel:
  - User growth, tier distribution, active subscriptions
  - Revenue (confirmed payments by method, plan, network)
  - Signal performance (win rate, by strategy, by symbol)
  - System health (WS hub stats, connector status)
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ws.hub import ws_hub
from app.auth.deps import require_admin
from app.marketdata.engine import marketdata_engine
from app.models.billing import BillingPlan, PaymentOrder, Subscription, UsdtTransfer
from app.models.database import get_db
from app.models.user import User
from app.utils.cache import cached
from app.utils.redis import get_redis

router = APIRouter(prefix="/admin", tags=["admin"])


# ----------------------------------------------------------------- overview
@router.get("/overview")
@cached(ttl=10, key_prefix="admin_overview")
async def admin_overview(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """High-level platform overview — counts, revenue, active subs."""
    # total users
    total_users = await db.scalar(select(func.count(User.id)))
    # active subscriptions
    active_subs = await db.scalar(
        select(func.count(Subscription.id)).where(Subscription.status == "active")
    )
    # total confirmed revenue (USDT)
    total_revenue = await db.scalar(
        select(func.coalesce(func.sum(PaymentOrder.amount), 0)).where(
            PaymentOrder.status == "confirmed"
        )
    )
    # pending payments
    pending_payments = await db.scalar(
        select(func.count(PaymentOrder.id)).where(PaymentOrder.status == "pending")
    )
    # pending card2card reviews
    pending_reviews = await db.scalar(
        select(func.count(PaymentOrder.id)).where(
            PaymentOrder.status == "pending",
            PaymentOrder.method == "card2card",
            PaymentOrder.receipt_path.isnot(None),
        )
    )

    return {
        "users": {
            "total": total_users or 0,
            "active_subscriptions": active_subs or 0,
        },
        "revenue": {
            "total_usdt": float(total_revenue or 0),
        },
        "payments": {
            "pending": pending_payments or 0,
            "pending_reviews": pending_reviews or 0,
        },
        "ws_hub": ws_hub.get_stats(),
        "connectors": [c.name for c in marketdata_engine.connectors],
        "symbols_tracked": list(marketdata_engine.orderbooks.keys()),
    }


# ----------------------------------------------------------------- users
@router.get("/users")
async def admin_list_users(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    """List all users with pagination."""
    result = await db.execute(
        select(User)
        .order_by(User.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    users = result.scalars().all()
    total = await db.scalar(select(func.count(User.id)))
    return {
        "users": [u.to_dict() for u in users],
        "total": total or 0,
        "limit": limit,
        "offset": offset,
    }


@router.get("/users/tiers")
@cached(ttl=15, key_prefix="admin_tiers")
async def admin_tier_distribution(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """User count by tier."""
    result = await db.execute(
        select(User.tier, func.count(User.id)).group_by(User.tier)
    )
    tiers = {row[0]: row[1] for row in result.all()}
    return {"tiers": tiers, "total": sum(tiers.values())}


# ----------------------------------------------------------------- revenue
@router.get("/revenue")
@cached(ttl=15, key_prefix="admin_revenue")
async def admin_revenue(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    days: int = Query(30, ge=1, le=365, description="Lookback days"),
) -> dict:
    """Revenue breakdown by method, plan, and network."""
    since = datetime.now(timezone.utc) - timedelta(days=days)

    # by method
    result = await db.execute(
        select(PaymentOrder.method, func.sum(PaymentOrder.amount), func.count(PaymentOrder.id))
        .where(PaymentOrder.status == "confirmed", PaymentOrder.confirmed_at >= since)
        .group_by(PaymentOrder.method)
    )
    by_method = {
        row[0]: {"amount": float(row[1] or 0), "count": row[2]}
        for row in result.all()
    }

    # by plan
    result = await db.execute(
        select(BillingPlan.code, func.sum(PaymentOrder.amount), func.count(PaymentOrder.id))
        .join(PaymentOrder, PaymentOrder.plan_id == BillingPlan.id)
        .where(PaymentOrder.status == "confirmed", PaymentOrder.confirmed_at >= since)
        .group_by(BillingPlan.code)
    )
    by_plan = {
        row[0]: {"amount": float(row[1] or 0), "count": row[2]}
        for row in result.all()
    }

    # by network (USDT only)
    result = await db.execute(
        select(PaymentOrder.network, func.sum(PaymentOrder.amount), func.count(PaymentOrder.id))
        .where(
            PaymentOrder.status == "confirmed",
            PaymentOrder.method.like("usdt%"),
            PaymentOrder.confirmed_at >= since,
        )
        .group_by(PaymentOrder.network)
    )
    by_network = {
        (row[0] or "unknown"): {"amount": float(row[1] or 0), "count": row[2]}
        for row in result.all()
    }

    # total
    total = await db.scalar(
        select(func.coalesce(func.sum(PaymentOrder.amount), 0)).where(
            PaymentOrder.status == "confirmed", PaymentOrder.confirmed_at >= since
        )
    )

    return {
        "period_days": days,
        "total_usdt": float(total or 0),
        "by_method": by_method,
        "by_plan": by_plan,
        "by_network": by_network,
    }


@router.get("/revenue/daily")
@cached(ttl=60, key_prefix="admin_revenue_daily")
async def admin_revenue_daily(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    days: int = Query(30, ge=1, le=90),
) -> dict:
    """Daily revenue for charting."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    result = await db.execute(
        select(
            func.date_trunc("day", PaymentOrder.confirmed_at).label("day"),
            func.sum(PaymentOrder.amount).label("revenue"),
            func.count(PaymentOrder.id).label("count"),
        )
        .where(PaymentOrder.status == "confirmed", PaymentOrder.confirmed_at >= since)
        .group_by("day")
        .order_by("day")
    )
    daily = [
        {
            "date": row[0].isoformat() if row[0] else None,
            "revenue": float(row[1] or 0),
            "count": row[2],
        }
        for row in result.all()
    ]
    return {"daily": daily, "days": days}


# ----------------------------------------------------------------- subscriptions
@router.get("/subscriptions")
@cached(ttl=15, key_prefix="admin_subs")
async def admin_subscriptions(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Active subscriptions summary."""
    result = await db.execute(
        select(Subscription.status, func.count(Subscription.id))
        .group_by(Subscription.status)
    )
    by_status = {row[0]: row[1] for row in result.all()}

    # expiring soon (within 3 days)
    soon = datetime.now(timezone.utc) + timedelta(days=3)
    expiring = await db.scalar(
        select(func.count(Subscription.id)).where(
            Subscription.status == "active",
            Subscription.expires_at <= soon,
        )
    )
    return {
        "by_status": by_status,
        "expiring_soon": expiring or 0,
    }


# ----------------------------------------------------------------- signals
@router.get("/signals/performance")
async def admin_signal_performance(
    admin: Annotated[User, Depends(require_admin)],
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    """Signal win-rate analytics from recent signals stored in Redis."""
    r = get_redis()
    raw = await r.lrange("signals:recent", 0, limit - 1)
    signals = []
    for item in raw:
        if isinstance(item, bytes):
            item = item.decode()
        try:
            signals.append(json.loads(item))
        except json.JSONDecodeError:
            continue

    if not signals:
        return {"total": 0, "win_rate": 0, "by_strategy": {}, "by_symbol": {}}

    # count by status
    status_counts: dict[str, int] = {}
    by_strategy: dict[str, dict[str, int]] = {}
    by_symbol: dict[str, dict[str, int]] = {}

    for s in signals:
        status = s.get("status", "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        symbol = s.get("symbol", "unknown")
        if symbol not in by_symbol:
            by_symbol[symbol] = {"total": 0, "wins": 0, "losses": 0}
        by_symbol[symbol]["total"] += 1
        if status in ("closed_win", "hit_tp1", "hit_tp2", "hit_tp3"):
            by_symbol[symbol]["wins"] += 1
        elif status in ("closed_loss", "hit_sl"):
            by_symbol[symbol]["losses"] += 1

        for strat in s.get("strategies", []):
            if strat not in by_strategy:
                by_strategy[strat] = {"total": 0, "wins": 0, "losses": 0}
            by_strategy[strat]["total"] += 1
            if status in ("closed_win", "hit_tp1", "hit_tp2", "hit_tp3"):
                by_strategy[strat]["wins"] += 1
            elif status in ("closed_loss", "hit_sl"):
                by_strategy[strat]["losses"] += 1

    wins = status_counts.get("closed_win", 0) + status_counts.get("hit_tp1", 0) + status_counts.get("hit_tp2", 0) + status_counts.get("hit_tp3", 0)
    losses = status_counts.get("closed_loss", 0) + status_counts.get("hit_sl", 0)
    resolved = wins + losses
    win_rate = (wins / resolved * 100) if resolved > 0 else 0

    # avg confidence
    avg_conf = sum(s.get("confidence", 0) for s in signals) / len(signals) if signals else 0
    avg_rr = sum(s.get("risk_reward", 0) for s in signals) / len(signals) if signals else 0

    return {
        "total": len(signals),
        "resolved": resolved,
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 1),
        "avg_confidence": round(avg_conf, 1),
        "avg_rr": round(avg_rr, 2),
        "status_counts": status_counts,
        "by_strategy": by_strategy,
        "by_symbol": by_symbol,
    }


# ----------------------------------------------------------------- usdt transfers
@router.get("/usdt/transfers")
async def admin_usdt_transfers(
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    """Recent USDT transfers detected by the scanner."""
    result = await db.execute(
        select(UsdtTransfer)
        .order_by(UsdtTransfer.detected_at.desc())
        .limit(limit)
    )
    transfers = result.scalars().all()
    return {
        "transfers": [
            {
                "id": t.id,
                "network": t.network,
                "tx_hash": t.tx_hash,
                "from_addr": t.from_addr,
                "to_addr": t.to_addr,
                "amount": float(t.amount),
                "matched_order_id": t.matched_order_id,
                "block_number": t.block_number,
                "confirmations": t.confirmations,
                "status": t.status,
                "detected_at": t.detected_at.isoformat() if t.detected_at else None,
            }
            for t in transfers
        ],
        "count": len(transfers),
    }
