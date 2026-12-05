"""Live counters for the 18+ entry screen and the admin dashboard."""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from keyboards import LANGUAGES
from models import (
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_IN_CHAT,
    STATUS_WAITING_ACCEPT,
    User,
)


async def _count(session: AsyncSession, *conditions) -> int:
    stmt = select(func.count(User.id)).where(User.role == ROLE_GIRL, *conditions)
    return int((await session.execute(stmt)).scalar() or 0)


async def girls_online_count(session: AsyncSession) -> int:
    """Girls who flipped the online switch (available or busy)."""
    return await _count(session, User.is_online.is_(True), User.is_banned.is_(False))


async def girls_in_chat_count(session: AsyncSession) -> int:
    return await _count(session, User.status == STATUS_IN_CHAT)


async def girls_waiting_accept_count(session: AsyncSession) -> int:
    return await _count(session, User.status == STATUS_WAITING_ACCEPT)


async def girls_available_count(
    session: AsyncSession, language: Optional[str] = None
) -> int:
    conditions = [
        User.is_online.is_(True),
        User.is_banned.is_(False),
        User.status == STATUS_AVAILABLE,
    ]
    if language:
        conditions.append(User.language == language)
    return await _count(session, *conditions)


async def girls_by_language(session: AsyncSession) -> dict[str, int]:
    """Available girls per matching language (every known language present)."""
    stmt = (
        select(User.language, func.count(User.id))
        .where(
            User.role == ROLE_GIRL,
            User.is_online.is_(True),
            User.is_banned.is_(False),
            User.status == STATUS_AVAILABLE,
        )
        .group_by(User.language)
    )
    counts = {code: 0 for code in LANGUAGES}
    for language, total in (await session.execute(stmt)).all():
        counts[str(language or "en")] = int(total or 0)
    return counts


async def entry_snapshot(session: AsyncSession, user: User) -> dict[str, Any]:
    """Everything the 18+ entry screen shows before anything is charged."""
    return {
        "online": await girls_online_count(session),
        "in_chat": await girls_in_chat_count(session),
        "waiting": await girls_waiting_accept_count(session),
        "by_language": await girls_by_language(session),
        "credits": int(user.credits or 0),
    }
