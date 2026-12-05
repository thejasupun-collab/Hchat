"""Read-only analytics/queries that power the admin dashboard."""

from __future__ import annotations

import logging
import time
from datetime import timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import (
    CHAT_ADULT,
    PAYMENT_CONSUMED,
    PAYMENT_CREDITED,
    PAYMENT_REFUND_PENDING,
    PAYMENT_REFUNDED,
    ROLE_GIRL,
    STATUS_IN_CHAT,
    STATUS_WAITING_ACCEPT,
    AdminAction,
    Chat,
    HostEarning,
    MatchQueue,
    Payment,
    RedeemCode,
    ReferralReward,
    Report,
    User,
    utcnow,
)

log = logging.getLogger(__name__)

STARTED_AT = time.time()
_STORAGE_NAME = "?"


def set_storage_name(name: str) -> None:
    """Called from main.build_app so /health can report the FSM backend."""
    global _STORAGE_NAME
    _STORAGE_NAME = name


def storage_name() -> str:
    return _STORAGE_NAME


# ---------------------------------------------------------------- action log
async def log_action(
    session: AsyncSession,
    admin_id: int,
    action: str,
    target: Optional[str] = None,
    details: Optional[str] = None,
) -> None:
    session.add(
        AdminAction(
            admin_id=admin_id,
            action=action[:32],
            target=(str(target)[:64] if target is not None else None),
            details=(details[:255] if details else None),
        )
    )
    await session.commit()


async def recent_actions(session: AsyncSession, limit: int = 15) -> list[AdminAction]:
    stmt = select(AdminAction).order_by(AdminAction.id.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


# ------------------------------------------------------------------ dashboard
def _as_aware(value):
    """SQLite returns naive datetimes; make them comparable with utcnow()."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _day_ago(hours: int) -> Any:
    return utcnow() - timedelta(hours=hours)


async def dashboard(session: AsyncSession) -> dict[str, Any]:
    day = _day_ago(24)
    week = _day_ago(24 * 7)

    total_users = int(await session.scalar(select(func.count(User.id))) or 0)
    new_users = int(
        await session.scalar(select(func.count(User.id)).where(User.created_at >= day)) or 0
    )
    active_users = int(
        await session.scalar(select(func.count(User.id)).where(User.last_seen_at >= day))
        or 0
    )
    hosts_online = int(
        await session.scalar(
            select(func.count(User.id)).where(
                User.role == ROLE_GIRL, User.is_online.is_(True)
            )
        )
        or 0
    )
    queued = int(await session.scalar(select(func.count(MatchQueue.id))) or 0)
    active_chats = int(
        await session.scalar(select(func.count(Chat.id)).where(Chat.is_active.is_(True)))
        or 0
    )

    revenue_today = int(
        await session.scalar(
            select(func.coalesce(func.sum(Payment.stars), 0)).where(
                Payment.status == PAYMENT_CONSUMED, Payment.created_at >= day
            )
        )
        or 0
    )
    revenue_week = int(
        await session.scalar(
            select(func.coalesce(func.sum(Payment.stars), 0)).where(
                Payment.status == PAYMENT_CONSUMED, Payment.created_at >= week
            )
        )
        or 0
    )
    refunds_today = int(
        await session.scalar(
            select(func.count(Payment.id)).where(
                Payment.status == PAYMENT_REFUNDED, Payment.resolved_at >= day
            )
        )
        or 0
    )
    refund_pending = int(
        await session.scalar(
            select(func.count(Payment.id)).where(
                Payment.status == PAYMENT_REFUND_PENDING
            )
        )
        or 0
    )
    credited = int(
        await session.scalar(
            select(func.count(Payment.id)).where(
                Payment.status == PAYMENT_CREDITED, Payment.resolved_at >= day
            )
        )
        or 0
    )

    matches_today = int(
        await session.scalar(
            select(func.count(Chat.id)).where(Chat.start_time >= day)
        )
        or 0
    )
    adult_today = int(
        await session.scalar(
            select(func.count(Chat.id)).where(
                Chat.start_time >= day, Chat.chat_type == CHAT_ADULT
            )
        )
        or 0
    )
    avg_rating = await session.scalar(
        select(func.avg(Chat.rating)).where(
            Chat.rating.is_not(None), Chat.start_time >= week
        )
    )
    pending_earnings = int(
        await session.scalar(
            select(func.coalesce(func.sum(HostEarning.amount), 0)).where(
                HostEarning.status == "pending"
            )
        )
        or 0
    )
    open_reports = int(
        await session.scalar(
            select(func.count(Report.id)).where(Report.status == "open")
        )
        or 0
    )

    girls_in_chat = int(
        await session.scalar(
            select(func.count(User.id)).where(
                User.role == ROLE_GIRL, User.status == STATUS_IN_CHAT
            )
        )
        or 0
    )
    girls_waiting = int(
        await session.scalar(
            select(func.count(User.id)).where(
                User.role == ROLE_GIRL, User.status == STATUS_WAITING_ACCEPT
            )
        )
        or 0
    )
    credits_spend_today = int(
        await session.scalar(
            select(func.coalesce(func.sum(Payment.stars), 0)).where(
                Payment.status == PAYMENT_CONSUMED,
                Payment.created_at >= day,
                Payment.note == "credits",
            )
        )
        or 0
    )
    referral_rewards = int(
        await session.scalar(
            select(func.coalesce(func.sum(ReferralReward.amount), 0))
        )
        or 0
    )
    redeem_credits = int(
        await session.scalar(
            select(func.coalesce(func.sum(RedeemCode.credits * RedeemCode.used_count), 0))
        )
        or 0
    )

    paid_attempts = revenue_today / 100 if False else None  # placeholder guard
    conversion = 0.0
    if matches_today:
        conversion = min(100.0, adult_today / matches_today * 100)

    return {
        "total_users": total_users,
        "new_users": new_users,
        "active_users": active_users,
        "hosts_online": hosts_online,
        "queued": queued,
        "active_chats": active_chats,
        "revenue_today": revenue_today,
        "revenue_week": revenue_week,
        "refunds_today": refunds_today,
        "refund_pending": refund_pending,
        "credited_today": credited,
        "matches_today": matches_today,
        "adult_today": adult_today,
        "avg_rating": float(avg_rating) if avg_rating is not None else 0.0,
        "pending_earnings": pending_earnings,
        "open_reports": open_reports,
        "conversion": conversion,
        "girls_in_chat": girls_in_chat,
        "girls_waiting": girls_waiting,
        "credits_spend_today": credits_spend_today,
        "stars_spend_today": max(0, revenue_today - credits_spend_today),
        "referral_rewards": referral_rewards,
        "redeem_credits": redeem_credits,
    }


# ---------------------------------------------------------------------- health
async def health(session: AsyncSession, storage_name: str = "?") -> dict[str, Any]:
    started = time.perf_counter()
    ok = True
    try:
        await session.execute(select(func.count(User.id)))
    except Exception:
        ok = False
        log.exception("Health check: database query failed")
    db_ms = (time.perf_counter() - started) * 1000

    active_chats = int(
        await session.scalar(select(func.count(Chat.id)).where(Chat.is_active.is_(True)))
        or 0
    )
    queued = int(await session.scalar(select(func.count(MatchQueue.id))) or 0)

    from services.offers import offers  # local import: cheap + avoids cycles
    from services.tasks import count as task_count

    return {
        "db_ok": ok,
        "db_ms": db_ms,
        "storage": storage_name,
        "uptime_s": int(time.time() - STARTED_AT),
        "background_tasks": task_count(),
        "pending_offers": offers.count(),
        "active_chats": active_chats,
        "queued": queued,
    }


# ---------------------------------------------------------------- transactions
async def recent_payments(
    session: AsyncSession, limit: int = 15, status: Optional[str] = None
) -> list[Payment]:
    stmt = select(Payment).order_by(Payment.id.desc()).limit(limit)
    if status:
        stmt = stmt.where(Payment.status == status)
    return list((await session.execute(stmt)).scalars().all())


# ------------------------------------------------------------------ user lookup
async def user_snapshot(session: AsyncSession, raw: str) -> Optional[dict[str, Any]]:
    """Look a user up by numeric id or @username."""
    needle = (raw or "").strip()
    if not needle:
        return None

    user: Optional[User] = None
    if needle.lstrip("-").isdigit():
        user = await session.scalar(
            select(User).where(User.telegram_id == int(needle))
        )
    else:
        username = needle.lstrip("@")
        user = await session.scalar(
            select(User).where(func.lower(User.username) == username.lower())
        )
    if user is None:
        return None

    chats = int(
        await session.scalar(
            select(func.count(Chat.id)).where(
                (Chat.guy_id == user.id) | (Chat.girl_id == user.id)
            )
        )
        or 0
    )
    reports = int(
        await session.scalar(
            select(func.count(Report.id)).where(Report.reported_id == user.id)
        )
        or 0
    )
    payments = int(
        await session.scalar(
            select(func.coalesce(func.sum(Payment.stars), 0)).where(
                Payment.user_id == user.id, Payment.status == PAYMENT_CONSUMED
            )
        )
        or 0
    )
    pending = int(
        await session.scalar(
            select(func.coalesce(func.sum(HostEarning.amount), 0)).where(
                HostEarning.host_id == user.id, HostEarning.status == "pending"
            )
        )
        or 0
    )
    return {
        "user": user,
        "chats": chats,
        "reports": reports,
        "spent_stars": payments,
        "pending_earnings": pending,
    }


async def add_credits(session: AsyncSession, user: User, delta: int) -> int:
    user.credits = max(0, user.credits + delta)
    await session.commit()
    return user.credits


# ------------------------------------------------------------------- exports
USER_EXPORT_FIELDS = (
    "telegram_id",
    "username",
    "full_name",
    "role",
    "language",
    "ui_language",
    "is_online",
    "status",
    "credits",
    "total_earnings",
    "trust_score",
    "chats_count",
    "messages",
    "is_banned",
    "created_at",
    "last_seen_at",
)


async def export_users(session: AsyncSession) -> list[dict[str, Any]]:
    """Every user's info as plain rows (for the admin CSV download)."""
    stmt = select(User).order_by(User.id.asc())
    users = (await session.execute(stmt)).scalars().all()
    return [
        {
            "telegram_id": u.telegram_id,
            "username": u.username or "",
            "full_name": u.full_name or "",
            "role": u.role,
            "language": u.language,
            "ui_language": u.ui_language,
            "is_online": "yes" if u.is_online else "no",
            "status": u.status,
            "credits": u.credits,
            "total_earnings": u.total_earnings,
            "trust_score": u.trust_score,
            "chats_count": u.chats_count,
            "messages": u.messages,
            "is_banned": "yes" if u.is_banned else "no",
            "created_at": u.created_at.strftime("%Y-%m-%d %H:%M") if u.created_at else "",
            "last_seen_at": u.last_seen_at.strftime("%Y-%m-%d %H:%M") if u.last_seen_at else "",
        }
        for u in users
    ]


# ------------------------------------------------------------------- queue view
async def queue_snapshot(session: AsyncSession, limit: int = 15):
    stmt = (
        select(MatchQueue.id, User.telegram_id, MatchQueue.created_at, MatchQueue.language)
        .join(User, User.id == MatchQueue.user_id)
        .order_by(MatchQueue.created_at.asc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    now = utcnow()
    out = []
    for _id, telegram_id, created_at, language in rows:
        created = _as_aware(created_at)
        wait = (now - created) if created else timedelta(0)
        out.append(
            {
                "telegram_id": telegram_id,
                "language": language,
                "wait_s": int(wait.total_seconds()),
            }
        )
    return out


async def clear_queue(session: AsyncSession) -> int:
    from sqlalchemy import delete

    result = await session.execute(delete(MatchQueue))
    await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


# --------------------------------------------------------------------- segments
async def recipients(session: AsyncSession, segment: str = "all") -> list[int]:
    day = _day_ago(24)
    stmt = select(User.telegram_id).where(User.is_banned.is_(False))
    if segment == "active":
        stmt = stmt.where(User.last_seen_at >= day)
    elif segment == "hosts":
        stmt = stmt.where(User.role == ROLE_GIRL)
    elif segment == "guys":
        stmt = stmt.where(User.role == "guy")
    elif segment == "girls_online":
        stmt = stmt.where(User.role == ROLE_GIRL, User.is_online.is_(True))
    return list((await session.execute(stmt)).scalars().all())

