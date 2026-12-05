"""Session lifecycle: start, end, expiry sweeper and startup reconciliation."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

from aiogram import Bot
from sqlalchemy import delete, select, update

from config import EARN_CREDITS_PER_CHAT
from database import Database
from keyboards import idle_check_keyboard, rating_keyboard, stay_online_keyboard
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

# Reasons that count as a *successful* end of a paid 18+ session. A crash
# (``restart``) or a host abandoning the chat (``host_offline``) does not pay.
SUCCESS_END_REASONS = {"timeout", "stop", "partner_left"}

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
    bot: Optional[Bot] = None,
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

        # Referral spend milestone: only counts money actually consumed.
        if bot is not None and payment_id is not None:
            from services import referrals  # local import avoids a cycle

            referrer, reward = await referrals.on_spend(session, guy)
            if referrer is not None and reward:
                await notify(
                    bot,
                    referrer.telegram_id,
                    t(
                        referrer.ui_language,
                        "referral.reward_spend",
                        amount=reward,
                        target=runtime.get_int("referral_spend_target"),
                    ),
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
                # After any chat ends, online girls go OFFLINE.
                # They get a "Stay Online" button to re-enter the host pool.
                user.is_online = False
                user.status = STATUS_OFFLINE
                user.idle_check_at = None
            else:
                user.status = STATUS_OFFLINE

        # A successfully completed 18+ chat credits the host. Safe against
        # double-crediting because end_chat runs at most once per chat (it
        # returns early when the chat is already inactive).
        if (
            chat.chat_type == CHAT_ADULT
            and reason in SUCCESS_END_REASONS
            and chat.girl_id is not None
        ):
            host = await session.get(User, chat.girl_id)
            if host is not None and host.role == ROLE_GIRL:
                host.total_credits += EARN_CREDITS_PER_CHAT
                if host.first_earn_date is None:
                    host.first_earn_date = utcnow()
                log.info(
                    "Host %s +%d credits (balance %d) for chat #%s",
                    host.telegram_id,
                    EARN_CREDITS_PER_CHAT,
                    host.total_credits,
                    chat.id,
                )

        # Also remove both users from the MatchQueue to prevent stale queue entries.
        await session.execute(
            delete(MatchQueue).where(
                MatchQueue.user_id.in_([chat.guy_id, chat.girl_id])
            )
        )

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

    # After adult chat ends, offer the host the "Stay Online" choice.
    if chat.chat_type == CHAT_ADULT and host is not None:
        await notify(
            bot,
            host.telegram_id,
            t(host_lang, "session.chat_ended"),
            reply_markup=stay_online_keyboard(host_lang),
        )

    if chat.chat_type == CHAT_ADULT and guy is not None:
        await notify(
            bot,
            guy.telegram_id,
            t(guy_lang, "session.rate_prompt"),
            reply_markup=rating_keyboard(chat.id),
        )


IDLE_CHECK_MINUTES = 30
IDLE_TIMEOUT_MINUTES = 5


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


async def idle_check_once(bot: Bot, db: Database) -> int:
    """Check online girls who haven't had a chat recently.

    First pass: send "Are you still there?" after 30 min idle.
    Second pass: auto-offline after 5 more min with no response.
    """
    now = utcnow()
    offline_count = 0
    check_count = 0

    async with db.session() as session:
        # Phase 1: Girls who have been idle > 30 min and not yet asked.
        idle_cutoff = now - timedelta(minutes=IDLE_CHECK_MINUTES)
        stmt = select(User).where(
            User.role == ROLE_GIRL,
            User.is_online.is_(True),
            User.status == STATUS_AVAILABLE,
            User.idle_check_at.is_(None),
            User.last_seen_at <= idle_cutoff,
        )
        girls_to_check = list((await session.execute(stmt)).scalars().all())

        for girl in girls_to_check:
            girl.idle_check_at = now
            lang = girl.ui_language or "en"
            await notify(
                bot,
                girl.telegram_id,
                t(lang, "session.idle_check"),
                reply_markup=idle_check_keyboard(lang),
            )
            check_count += 1

        # Phase 2: Girls who were asked > 5 min ago and never responded.
        timeout_cutoff = now - timedelta(minutes=IDLE_TIMEOUT_MINUTES)
        stmt2 = select(User).where(
            User.role == ROLE_GIRL,
            User.is_online.is_(True),
            User.idle_check_at.is_not(None),
            User.idle_check_at <= timeout_cutoff,
        )
        girls_to_offline = list((await session.execute(stmt2)).scalars().all())

        for girl in girls_to_offline:
            girl.is_online = False
            girl.status = STATUS_OFFLINE
            girl.idle_check_at = None
            lang = girl.ui_language or "en"
            await notify(bot, girl.telegram_id, t(lang, "session.idle_timeout"))
            offline_count += 1

        await session.commit()

    if check_count or offline_count:
        log.info(
            "Idle check: %d asked, %d auto-offline",
            check_count,
            offline_count,
        )
    return offline_count


async def sweeper(bot: Bot, db: Database) -> None:
    log.info("Session sweeper started (every %ss)", SWEEP_INTERVAL_SECONDS)
    while True:
        try:
            await sweep_once(bot, db)
            await idle_check_once(bot, db)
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

