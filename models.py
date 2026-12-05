"""SQLAlchemy 2.0 (async) models for Hchat."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------- enums
ROLE_UNKNOWN, ROLE_GUY, ROLE_GIRL = "unknown", "guy", "girl"

STATUS_OFFLINE = "offline"
STATUS_AVAILABLE = "available"
STATUS_QUEUED = "queued"
STATUS_WAITING_ACCEPT = "waiting_accept"
STATUS_IN_CHAT = "in_chat"

CHAT_NORMAL, CHAT_ADULT = "normal", "adult"

PAYMENT_PAID = "paid"
PAYMENT_CONSUMED = "consumed"
PAYMENT_REFUNDED = "refunded"
PAYMENT_REFUND_PENDING = "refund_pending"
PAYMENT_CREDITED = "credited"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64))
    full_name: Mapped[str] = mapped_column(String(128), default="")
    role: Mapped[str] = mapped_column(String(16), default=ROLE_UNKNOWN)
    language: Mapped[str] = mapped_column(String(8), default="en")
    ui_language: Mapped[str] = mapped_column(String(8), default="en")

    is_online: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(24), default=STATUS_OFFLINE)

    credits: Mapped[int] = mapped_column(Integer, default=0)
    total_earnings: Mapped[int] = mapped_column(Integer, default=0)
    trust_score: Mapped[int] = mapped_column(Integer, default=0)
    messages: Mapped[int] = mapped_column(Integer, default=0)
    chats_count: Mapped[int] = mapped_column(Integer, default=0)

    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    ban_reason: Mapped[Optional[str]] = mapped_column(String(255))

    terms_accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    birth_year: Mapped[Optional[int]] = mapped_column(Integer)
    age_confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def is_adult_verified(self) -> bool:
        return self.age_confirmed_at is not None


class Chat(Base):
    """One anonymous session.

    ``guy_id`` is the payer/initiator; ``girl_id`` is the partner (the host for
    adult chats). Normal chats reuse the same columns for both partners.
    """

    __tablename__ = "chats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guy_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    girl_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), index=True)
    chat_type: Mapped[str] = mapped_column(String(16), default=CHAT_NORMAL)
    language: Mapped[str] = mapped_column(String(8), default="en")

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[Optional[str]] = mapped_column(String(32))

    rating: Mapped[Optional[int]] = mapped_column(Integer)
    rated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class MatchQueue(Base):
    __tablename__ = "match_queue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    chat_type: Mapped[str] = mapped_column(String(16), default=CHAT_NORMAL)
    language: Mapped[str] = mapped_column(String(8), default="en")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Payment(Base):
    """Telegram Stars payment — ``charge_id`` is required to issue a refund."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    payload: Mapped[str] = mapped_column(String(128))
    charge_id: Mapped[Optional[str]] = mapped_column(String(128))
    stars: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default=PAYMENT_PAID, index=True)
    chat_id: Mapped[Optional[int]] = mapped_column(ForeignKey("chats.id"))
    note: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class HostEarning(Base):
    """Ledger of what the platform owes a host. Payouts happen off-platform."""

    __tablename__ = "host_earnings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    chat_id: Mapped[Optional[int]] = mapped_column(ForeignKey("chats.id"))
    amount: Mapped[int] = mapped_column(Integer, default=0)
    rating: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    paid_by: Mapped[Optional[int]] = mapped_column(BigInteger)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reporter_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    reported_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    chat_id: Mapped[Optional[int]] = mapped_column(ForeignKey("chats.id"))
    reason: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BroadcastRecord(Base):
    __tablename__ = "broadcasts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    admin_id: Mapped[int] = mapped_column(BigInteger)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    total: Mapped[int] = mapped_column(Integer, default=0)
    delivered: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)


class BotSetting(Base):
    """Runtime-editable settings — the admin panel owns this table."""

    __tablename__ = "bot_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[Optional[int]] = mapped_column(BigInteger)


class SettingAudit(Base):
    __tablename__ = "settings_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), index=True)
    old_value: Mapped[Optional[str]] = mapped_column(String(64))
    new_value: Mapped[Optional[str]] = mapped_column(String(64))
    admin_id: Mapped[Optional[int]] = mapped_column(BigInteger)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdminAction(Base):
    """Every admin-side action, for the panel's activity log."""

    __tablename__ = "admin_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    admin_id: Mapped[int] = mapped_column(BigInteger, index=True)
    action: Mapped[str] = mapped_column(String(32), index=True)
    target: Mapped[Optional[str]] = mapped_column(String(64))
    details: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )



