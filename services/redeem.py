"""Promo / redeem codes that grant in-bot credits."""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import RedeemCode, RedeemUse, User, utcnow

log = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_NOT_FOUND = "not_found"
STATUS_INACTIVE = "inactive"
STATUS_EXPIRED = "expired"
STATUS_EXHAUSTED = "exhausted"
STATUS_USED = "used"


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite hands back naive datetimes; make them comparable with utcnow()."""
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def generate_code() -> str:
    raw = secrets.token_hex(4).upper()
    return f"HC-{raw[:4]}-{raw[4:]}"


async def create(
    session: AsyncSession,
    *,
    credits: int,
    max_uses: int = 1,
    days: int = 0,
    admin_id: Optional[int] = None,
) -> RedeemCode:
    code = generate_code()
    while await session.scalar(select(RedeemCode.id).where(RedeemCode.code == code)):
        code = generate_code()

    row = RedeemCode(
        code=code,
        credits=max(0, int(credits)),
        max_uses=max(1, int(max_uses)),
        created_by=admin_id,
        expires_at=(utcnow() + timedelta(days=days)) if days > 0 else None,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    log.info("Redeem code %s created (%s credits, %s uses)", code, credits, max_uses)
    return row


async def redeem(session: AsyncSession, user: User, raw_code: str) -> tuple[str, int]:
    """Returns (status, credits added)."""
    text = (raw_code or "").strip().upper()
    if not text:
        return STATUS_NOT_FOUND, 0

    code = await session.scalar(select(RedeemCode).where(RedeemCode.code == text))
    if code is None:
        return STATUS_NOT_FOUND, 0
    if not code.is_active:
        return STATUS_INACTIVE, 0

    expires = _aware(code.expires_at)
    if expires is not None and expires <= utcnow():
        return STATUS_EXPIRED, 0
    if code.used_count >= code.max_uses:
        return STATUS_EXHAUSTED, 0

    used = await session.scalar(
        select(RedeemUse.id).where(
            RedeemUse.code_id == code.id, RedeemUse.user_id == user.id
        )
    )
    if used is not None:
        return STATUS_USED, 0

    session.add(RedeemUse(code_id=code.id, user_id=user.id))
    code.used_count += 1
    user.credits += code.credits
    await session.commit()
    log.info(
        "Redeem %s used by %s (+%s credits)", code.code, user.telegram_id, code.credits
    )
    return STATUS_OK, code.credits


async def list_codes(session: AsyncSession, limit: int = 15) -> list[RedeemCode]:
    stmt = select(RedeemCode).order_by(RedeemCode.id.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def deactivate(session: AsyncSession, code_id: int) -> bool:
    code = await session.get(RedeemCode, code_id)
    if code is None:
        return False
    code.is_active = False
    await session.commit()
    return True


async def credits_issued(session: AsyncSession) -> int:
    stmt = select(
        func.coalesce(func.sum(RedeemCode.credits * RedeemCode.used_count), 0)
    )
    return int((await session.execute(stmt)).scalar() or 0)
