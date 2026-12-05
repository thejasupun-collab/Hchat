"""Paying-user → host matching, including the Accept / Ignore loop."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from aiogram import Bot
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from database import Database
from keyboards import accept_keyboard
from models import (
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_WAITING_ACCEPT,
    User,
)
from services import matching, payments, sessions
from services.i18n import t
from services.notify import notify
from services.offers import offers
from services.settings import runtime

log = logging.getLogger(__name__)

MAX_OFFERS_PER_SEARCH = 12


async def _lang_of(db: Database, telegram_id: int) -> str:
    async with db.session() as session:
        user = await matching.get_user(session, telegram_id)
    return (user.ui_language if user else None) or "en"


async def _claim_specific(
    session: AsyncSession, telegram_id: int, language: str
) -> Optional[User]:
    """Atomically reserve one specific host (used by "chat again")."""
    host = await matching.get_user(session, telegram_id)
    if host is None or host.role != ROLE_GIRL or host.is_banned:
        return None
    if not host.is_online or host.status != STATUS_AVAILABLE or host.language != language:
        return None

    result = await session.execute(
        update(User)
        .where(User.id == host.id, User.status == STATUS_AVAILABLE)
        .values(status=STATUS_WAITING_ACCEPT)
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        await session.rollback()
        return None
    await session.commit()
    await session.refresh(host)
    return host


async def _offer_to_host(
    bot: Bot,
    db: Database,
    *,
    guy_telegram_id: int,
    language: str,
    host: User,
    accept_timeout: int,
    payment_id: Optional[int],
) -> bool:
    """Ask one host to accept. Returns True when a chat started."""
    offer = offers.create(guy_telegram_id, host.telegram_id, language)
    host_lang = host.ui_language or "en"
    delivered = await notify(
        bot,
        host.telegram_id,
        t(
            host_lang,
            "adult.offer_prompt",
            language=language.upper(),
            timeout=accept_timeout,
        ),
        reply_markup=accept_keyboard(offer.token, host_lang),
    )

    if not delivered:
        offers.drop(offer.token)
        async with db.session() as session:
            await matching.release_host(session, host.id)
        return False

    try:
        await asyncio.wait_for(offer.event.wait(), timeout=accept_timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        offers.drop(offer.token)

    if not (offer.decided and offer.accepted):
        async with db.session() as session:
            await matching.release_host(session, host.id)
        await notify(
            bot,
            host.telegram_id,
            t(
                host_lang,
                "adult.offer_ignored" if offer.decided else "adult.offer_timeout",
            ),
        )
        return False

    chat = await sessions.start_adult_chat(
        db, guy_telegram_id, host.telegram_id, language, payment_id
    )
    if chat is None:
        async with db.session() as session:
            await matching.release_host(session, host.id)
        return False

    minutes = runtime.get_int("session_minutes")
    guy_lang = await _lang_of(db, guy_telegram_id)
    await notify(bot, guy_telegram_id, t(guy_lang, "adult.match_found", minutes=minutes))
    await notify(
        bot,
        host.telegram_id,
        t(
            host_lang,
            "adult.host_connected",
            minutes=minutes,
            min_rating=runtime.get_int("min_rating_for_earning"),
        ),
    )
    return True


async def run_host_search(
    bot: Bot,
    db: Database,
    *,
    guy_telegram_id: int,
    language: str,
    payment_id: Optional[int] = None,
    preferred_host_telegram_id: Optional[int] = None,
) -> bool:
    accept_timeout = runtime.get_int("accept_timeout_seconds")
    tried: set[int] = set()

    if preferred_host_telegram_id:
        tried.add(preferred_host_telegram_id)
        async with db.session() as session:
            host = await _claim_specific(session, preferred_host_telegram_id, language)
        if host is not None:
            if await _offer_to_host(
                bot,
                db,
                guy_telegram_id=guy_telegram_id,
                language=language,
                host=host,
                accept_timeout=accept_timeout,
                payment_id=payment_id,
            ):
                return True

    for _ in range(MAX_OFFERS_PER_SEARCH):
        async with db.session() as session:
            host = await matching.claim_next_host(session, language, tried)
        if host is None:
            break
        tried.add(host.telegram_id)
        if await _offer_to_host(
            bot,
            db,
            guy_telegram_id=guy_telegram_id,
            language=language,
            host=host,
            accept_timeout=accept_timeout,
            payment_id=payment_id,
        ):
            return True

    log.info("No host accepted for %s (%s)", guy_telegram_id, language)
    if payment_id is not None:
        await payments.settle_unmatched(bot, db, payment_id)
    else:
        await notify(
            bot, guy_telegram_id, t(await _lang_of(db, guy_telegram_id), "adult.no_host_accepted")
        )
    return False
