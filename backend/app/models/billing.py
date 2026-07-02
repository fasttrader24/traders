"""Billing ORM models — orders, bank cards, subscriptions, USDT transfers."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class BillingPlan(Base):
    __tablename__ = "billing_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    price_usdt: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    price_irr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)


class PaymentOrder(Base):
    __tablename__ = "payment_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    plan_id: Mapped[int] = mapped_column(ForeignKey("billing_plans.id"), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)  # usdt_trc20|usdt_bep20|card2card
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    suffix: Mapped[int] = mapped_column(Integer, nullable=False)  # cents used for matching
    network: Mapped[str | None] = mapped_column(String(8), nullable=True)  # tron|bsc|null
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    tx_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    receipt_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    assigned_card_id: Mapped[int | None] = mapped_column(ForeignKey("bank_cards.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BankCard(Base):
    __tablename__ = "bank_cards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bank_name: Mapped[str] = mapped_column(String(64), nullable=False)
    card_number: Mapped[str] = mapped_column(String(16), nullable=False)
    holder_name: Mapped[str] = mapped_column(String(128), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    daily_limit_irr: Mapped[int] = mapped_column(BigInteger, default=50_000_000, nullable=False)
    used_today_irr: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    plan_id: Mapped[int] = mapped_column(ForeignKey("billing_plans.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_order_id: Mapped[int | None] = mapped_column(ForeignKey("payment_orders.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UsdtTransfer(Base):
    __tablename__ = "usdt_transfers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    network: Mapped[str] = mapped_column(String(8), nullable=False)  # tron|bsc
    tx_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    from_addr: Mapped[str] = mapped_column(String(64), nullable=False)
    to_addr: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    matched_order_id: Mapped[int | None] = mapped_column(ForeignKey("payment_orders.id"), nullable=True)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    confirmations: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="detected", nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
