"""SQLAlchemy 2.0 (async) models for Hchat."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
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
    # Redeemable balance owed to a girl (100 credits == 1 USDT).
    total_credits: Mapped[int] = mapped_column(Integer, default=0)
    first_earn_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_payout_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    trust_score: Mapped[int] = mapped_column(Integer, default=0)
    messages: Mapped[int] = mapped_column(Integer, default=0)
    chats_count: Mapped[int] = mapped_column(Integer, default=0)

    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    ban_reason: Mapped[Optional[str]] = mapped_column(String(255))

    terms_accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    birth_year: Mapped[Optional[int]] = mapped_column(Integer)
    age_confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Girls must pick a matching language before they can go online.
    language_set_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Custom price (in Stars) this girl charges for 18+ chat. 0 = use global default.
    price_stars: Mapped[int] = mapped_column(Integer, default=0)
    # Age confirmed during signup for ALL users (not just adult chat).
    # Tracks when the user next needs an idle-check prompt (girls online mode).
    idle_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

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


class Tip(Base):
    """A tip sent during an active adult chat. 10% platform fee."""

    __tablename__ = "tips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    receiver_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    chat_id: Mapped[Optional[int]] = mapped_column(ForeignKey("chats.id"))
    stars: Mapped[int] = mapped_column(Integer, default=0)
    fee: Mapped[int] = mapped_column(Integer, default=0)  # 10% platform fee
    net: Mapped[int] = mapped_column(Integer, default=0)   # 90% to girl
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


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


class Referral(Base):
    """One row per invited user — a user can only be invited once."""

    __tablename__ = "referrals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    referrer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    referred_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReferralReward(Base):
    """Milestones already paid out — keeps every reward exactly-once."""

    __tablename__ = "referral_rewards"
    __table_args__ = (
        UniqueConstraint("referrer_id", "kind", "threshold", name="uq_referral_reward"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    referrer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="count")
    threshold: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RedeemCode(Base):
    """In-bot promo code that grants credits."""

    __tablename__ = "redeem_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    credits: Mapped[int] = mapped_column(Integer, default=0)
    max_uses: Mapped[int] = mapped_column(Integer, default=1)
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class RedeemUse(Base):
    """One row per user per code — the same user can never redeem twice."""

    __tablename__ = "redeem_uses"
    __table_args__ = (
        UniqueConstraint("code_id", "user_id", name="uq_redeem_use"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_id: Mapped[int] = mapped_column(ForeignKey("redeem_codes.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)



