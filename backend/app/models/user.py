"""User ORM model."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # tier is derived from active subscription, but cached here for fast checks
    tier: Mapped[str] = mapped_column(String(16), default="free", nullable=False)
    # Telegram chat id for per-user signal alerts (Elite tier feature)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # symbols the user wants Telegram alerts for (empty = all)
    alert_symbols: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "email": self.email,
            "username": self.username,
            "is_active": self.is_active,
            "is_admin": self.is_admin,
            "tier": self.tier,
            "telegram_chat_id": self.telegram_chat_id,
            "alert_symbols": self.alert_symbols,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
