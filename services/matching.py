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
    # Also reset the user's status if they were queued.
    user = await session.get(User, user_db_id)
    if user is not None and user.status == STATUS_QUEUED:
        user.status = (
            STATUS_AVAILABLE
            if (user.role == ROLE_GIRL and user.is_online)
            else STATUS_OFFLINE
        )
    await session.commit()


async def is_queued(session: AsyncSession, user_db_id: int) -> bool:
    """True when the user already has a ``MatchQueue`` row."""
    stmt = select(MatchQueue.id).where(MatchQueue.user_id == user_db_id).limit(1)
    return (await session.execute(stmt)).scalars().first() is not None


async def find_normal_partner(session: AsyncSession, user: User) -> Optional[Chat]:
    """Pair ``user`` with the oldest waiter in the normal queue, if any.

    Normal chat is free and role-agnostic: every queued user is a valid
    partner except those who are online (is_online=True) girls, who are
    reserved for the 18+ host pool (see :func:`claim_next_host`).
    """
    stmt = (
        select(MatchQueue.user_id)
        .where(MatchQueue.chat_type == CHAT_NORMAL, MatchQueue.user_id != user.id)
        .order_by(MatchQueue.created_at.asc())
        .limit(10)
    )
    candidates = list((await session.execute(stmt)).scalars().all())

    for candidate_id in candidates:
        partner = await session.get(User, candidate_id)
        if (
            partner is None
            or partner.is_banned
            or partner.is_online  # Online girls are only for 18+ adult chat
            or await get_active_chat(session, partner.id) is not None
        ):
            # Stale row: drop it and try the next waiter.
            await dequeue(session, candidate_id)
            continue

        # Close the read snapshot so the claim below sees a fresh queue state
        # (avoids SQLite "database is locked" when both sides tap at once).
        await session.commit()

        # Atomic claim: only one searcher can delete *both* rows, so a
        # simultaneous tap can never create two chats for the same pair.
        result = await session.execute(
            delete(MatchQueue).where(
                MatchQueue.chat_type == CHAT_NORMAL,
                MatchQueue.user_id.in_([user.id, partner.id]),
            )
        )
        if (result.rowcount or 0) != 2:  # type: ignore[attr-defined]
            # Someone else claimed a slot first: keep waiting unless we were
            # pulled into a chat by the other side of the race.
            if not await is_queued(session, user.id) and (
                await get_active_chat(session, user.id) is None
            ):
                session.add(
                    MatchQueue(
                        user_id=user.id,
                        chat_type=CHAT_NORMAL,
                        language=user.language or "en",
                    )
                )
            await session.commit()
            return None

        chat = Chat(
            guy_id=user.id,
            girl_id=partner.id,
            chat_type=CHAT_NORMAL,
            language=user.language or "en",
            is_active=True,
        )
        session.add(chat)
        user.status = STATUS_IN_CHAT
        partner.status = STATUS_IN_CHAT
        user.chats_count += 1
        partner.chats_count += 1
        await session.commit()
        await session.refresh(chat)
        log.info(
            "Normal chat #%s: %s <-> %s", chat.id, user.telegram_id, partner.telegram_id
        )
        return chat

    return None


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


async def get_random_available_host(
    session: AsyncSession, exclude_telegram_ids: set[int]
) -> Optional[User]:
    """Return ONE random girl who is ``available`` (language intentionally ignored).

    A girl's status only becomes ``available`` while she is in the host pool, so
    this is exactly the "role='girl' AND status='available'" query the 18+ flow
    needs. It never requires ``is_online`` so a girl who just went online is
    matched even before her row is refreshed.
    """
    stmt = select(User).where(
        User.role == ROLE_GIRL,
        User.status == STATUS_AVAILABLE,
        User.is_banned.is_(False),
    )
    if exclude_telegram_ids:
        stmt = stmt.where(User.telegram_id.notin_(exclude_telegram_ids))
    stmt = stmt.order_by(func.random()).limit(1)
    return (await session.execute(stmt)).scalars().first()


async def get_all_available_hosts(
    session: AsyncSession, language: str, exclude_telegram_ids: set[int]
) -> list[User]:
    """Return ALL available hosts (role=girl + status=available).

    NOTE: the language filter is intentionally DISABLED for now. A paid guy was
    stuck waiting because a girl who was online and available never got the
    offer — so we match on role/status only. ``language`` is kept for callers
    and tests; re-add ``User.language == language`` once matching is verified.
    """
    stmt = select(User).where(
        User.role == ROLE_GIRL,
        User.is_online.is_(True),
        User.status == STATUS_AVAILABLE,
        User.is_banned.is_(False),
        # TEMP: language filter disabled — see docstring above.
        # User.language == language,
    )
    if exclude_telegram_ids:
        stmt = stmt.where(User.telegram_id.notin_(exclude_telegram_ids))
    stmt = stmt.order_by(func.random())

    return list((await session.execute(stmt)).scalars().all())
