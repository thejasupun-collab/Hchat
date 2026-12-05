"""Queue handling, partner/host selection and chat lookups."""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models import (
    CHAT_NORMAL,
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_IN_CHAT,
    STATUS_OFFLINE,
    STATUS_QUEUED,
    STATUS_WAITING_ACCEPT,
    Chat,
    MatchQueue,
    User,
)

log = logging.getLogger(__name__)


async def get_user(session: AsyncSession, telegram_id: int) -> Optional[User]:
    stmt = select(User).where(User.telegram_id == telegram_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_active_chat(session: AsyncSession, user_db_id: int) -> Optional[Chat]:
    stmt = (
        select(Chat)
        .where(
            Chat.is_active.is_(True),
            (Chat.guy_id == user_db_id) | (Chat.girl_id == user_db_id),
        )
        .order_by(Chat.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalars().first()


async def enqueue(
    session: AsyncSession, user: User, chat_type: str, language: str
) -> None:
    await session.execute(delete(MatchQueue).where(MatchQueue.user_id == user.id))
    session.add(MatchQueue(user_id=user.id, chat_type=chat_type, language=language))
    user.status = STATUS_QUEUED
    await session.commit()


async def dequeue(session: AsyncSession, user_db_id: int) -> None:
    await session.execute(delete(MatchQueue).where(MatchQueue.user_id == user_db_id))
    await session.commit()


async def find_normal_partner(session: AsyncSession, user: User) -> Optional[Chat]:
    """Match against the oldest waiter in the normal queue, if any."""
    stmt = (
        select(MatchQueue)
        .where(MatchQueue.chat_type == CHAT_NORMAL, MatchQueue.user_id != user.id)
        .order_by(MatchQueue.created_at.asc())
        .limit(1)
    )
    entry = (await session.execute(stmt)).scalars().first()
    if entry is None:
        return None

    partner = await session.get(User, entry.user_id)
    if partner is None or partner.is_banned or partner.is_online is False:
        await dequeue(session, entry.user_id)
        return None

    chat = Chat(
        guy_id=user.id,
        girl_id=partner.id,
        chat_type=CHAT_NORMAL,
        language=user.language or "en",
    )
    session.add(chat)
    await session.execute(
        delete(MatchQueue).where(MatchQueue.user_id.in_([user.id, partner.id]))
    )
    user.status = STATUS_IN_CHAT
    partner.status = STATUS_IN_CHAT
    user.chats_count += 1
    partner.chats_count += 1
    await session.commit()
    await session.refresh(chat)
    log.info("Normal chat #%s: %s <-> %s", chat.id, user.telegram_id, partner.telegram_id)
    return chat


async def claim_next_host(
    session: AsyncSession, language: str, exclude_telegram_ids: set[int]
) -> Optional[User]:
    """Atomically reserve an available host (status -> waiting_accept)."""
    stmt = select(User.id).where(
        User.role == ROLE_GIRL,
        User.is_online.is_(True),
        User.status == STATUS_AVAILABLE,
        User.is_banned.is_(False),
        User.language == language,
    )
    if exclude_telegram_ids:
        stmt = stmt.where(User.telegram_id.notin_(exclude_telegram_ids))
    stmt = stmt.order_by(func.random()).limit(5)

    for host_id in (await session.execute(stmt)).scalars().all():
        result = await session.execute(
            update(User)
            .where(User.id == host_id, User.status == STATUS_AVAILABLE)
            .values(status=STATUS_WAITING_ACCEPT)
        )
        if result.rowcount:  # type: ignore[attr-defined]
            await session.commit()
            host = await session.get(User, host_id)
            if host is not None:
                await session.refresh(host)
            return host
        await session.rollback()
    return None


async def release_host(session: AsyncSession, host_db_id: int) -> None:
    host = await session.get(User, host_db_id)
    if host is None:
        return
    host.status = STATUS_AVAILABLE if host.is_online else STATUS_OFFLINE
    await session.commit()


async def online_host_count(session: AsyncSession, language: str) -> int:
    stmt = select(func.count(User.id)).where(
        User.role == ROLE_GIRL,
        User.is_online.is_(True),
        User.is_banned.is_(False),
        User.language == language,
    )
    return int((await session.execute(stmt)).scalar() or 0)
