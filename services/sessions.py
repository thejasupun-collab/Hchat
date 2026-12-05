"""Session lifecycle: start, end, expiry sweeper and startup reconciliation."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

from aiogram import Bot
from sqlalchemy import delete, select, update

from database import Database
from keyboards import rating_keyboard
from models import (
    CHAT_ADULT,
    PAYMENT_CONSUMED,
    PAYMENT_PAID,
    PAYMENT_REFUND_PENDING,
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_IN_CHAT,
    STATUS_OFFLINE,
    Chat,
    MatchQueue,
    Payment,
    User,
    utcnow,
)
from services import matching
from services.i18n import t
from services.notify import notify, notify_admins
from services.settings import runtime

log = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 30

END_KEYS = {
    "timeout": "session.end_timeout",
    "stop": "session.end_stop",
    "restart": "session.end_restart",
    "host_offline": "session.end_host_offline",
    "partner_left": "session.end_stop",
}


async def start_adult_chat(
    db: Database,
    guy_telegram_id: int,
    host_telegram_id: int,
    language: str,
    payment_id: Optional[int] = None,
) -> Optional[Chat]:
    minutes = runtime.get_int("session_minutes")
    async with db.session() as session:
        guy = await matching.get_user(session, guy_telegram_id)
        host = await matching.get_user(session, host_telegram_id)
        if guy is None or host is None:
            return None

        chat = Chat(
            guy_id=guy.id,
            girl_id=host.id,
            chat_type=CHAT_ADULT,
            language=language,
            expires_at=utcnow() + timedelta(minutes=minutes),
        )
        session.add(chat)
        await session.flush()

        guy.status = STATUS_IN_CHAT
        guy.chats_count += 1
        host.status = STATUS_IN_CHAT
        host.chats_count += 1

        if payment_id is not None:
            payment = await session.get(Payment, payment_id)
            if payment is not None:
                payment.status = PAYMENT_CONSUMED
                payment.chat_id = chat.id
                payment.resolved_at = utcnow()

        await session.commit()
        await session.refresh(chat)
        log.info(
            "Adult chat #%s started: %s <-> %s (%s min)",
            chat.id,
            guy_telegram_id,
            host_telegram_id,
            minutes,
        )
        return chat


async def end_chat(db: Database, chat_id: int, reason: str) -> Optional[Chat]:
    async with db.session() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None or not chat.is_active:
            return None
        chat.is_active = False
        chat.end_time = utcnow()
        chat.end_reason = reason

        for user_id in (chat.guy_id, chat.girl_id):
            if user_id is None:
                continue
            user = await session.get(User, user_id)
            if user is None:
                continue
            if user.role == ROLE_GIRL and user.is_online:
                user.status = STATUS_AVAILABLE
            else:
                user.status = STATUS_OFFLINE

        await session.commit()
        await session.refresh(chat)
        return chat


async def announce_end(bot: Bot, db: Database, chat: Chat, *, reason: str) -> None:
    async with db.session() as session:
        guy = await session.get(User, chat.guy_id)
        host = await session.get(User, chat.girl_id) if chat.girl_id else None
        guy_lang = guy.ui_language if guy else "en"
        host_lang = host.ui_language if host else "en"

    key = END_KEYS.get(reason, "session.end_generic")
    if guy is not None:
        await notify(bot, guy.telegram_id, t(guy_lang, key))
    if host is not None:
        await notify(bot, host.telegram_id, t(host_lang, key))
    if chat.chat_type == CHAT_ADULT and guy is not None:
        await notify(
            bot,
            guy.telegram_id,
            t(guy_lang, "session.rate_prompt"),
            reply_markup=rating_keyboard(chat.id),
        )


async def sweep_once(bot: Bot, db: Database) -> int:
    async with db.session() as session:
        stmt = select(Chat.id).where(
            Chat.is_active.is_(True),
            Chat.expires_at.is_not(None),
            Chat.expires_at <= utcnow(),
        )
        expired = list((await session.execute(stmt)).scalars().all())

    for chat_id in expired:
        chat = await end_chat(db, chat_id, "timeout")
        if chat is not None:
            await announce_end(bot, db, chat, reason="timeout")

    if expired:
        log.info("Sweeper closed %d expired chat(s)", len(expired))
    return len(expired)


async def sweeper(bot: Bot, db: Database) -> None:
    log.info("Session sweeper started (every %ss)", SWEEP_INTERVAL_SECONDS)
    while True:
        try:
            await sweep_once(bot, db)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            log.exception("Sweeper iteration failed")
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)


async def reconcile_on_startup(db: Database, bot: Optional[Bot] = None) -> None:
    """Never leave stale sessions or statuses behind after a crash/restart."""
    async with db.session() as session:
        active = list(
            (await session.execute(select(Chat).where(Chat.is_active.is_(True))))
            .scalars()
            .all()
        )
        for chat in active:
            chat.is_active = False
            chat.end_time = utcnow()
            chat.end_reason = "restart"
        await session.execute(update(User).values(is_online=False, status=STATUS_OFFLINE))
        await session.execute(delete(MatchQueue))
        await session.commit()

    if active:
        log.info("Startup reconcile: closed %d active chat(s)", len(active))
        if bot is not None:
            for chat in active:
                await announce_end(bot, db, chat, reason="restart")

    stuck: list[Payment] = []
    async with db.session() as session:
        cutoff = utcnow() - timedelta(minutes=10)
        stuck = list(
            (
                await session.execute(
                    select(Payment).where(
                        Payment.status == PAYMENT_PAID, Payment.created_at <= cutoff
                    )
                )
            )
            .scalars()
            .all()
        )
        for payment in stuck:
            payment.status = PAYMENT_REFUND_PENDING
            payment.note = "stuck after restart"
        if stuck:
            await session.commit()

    if stuck:
        log.warning("%d stuck payment(s) flagged as refund_pending", len(stuck))
        if bot is not None:
            await notify_admins(
                bot,
                f"⚠️ Restart එකට පස්සේ payment {len(stuck)}ක් stuck වුණා.\n"
                "/admin → 💫 Refund fails එකෙන් handle කරන්න.",
            )

