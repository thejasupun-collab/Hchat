"""Paying-user → host matching, broadcasting the offer to ALL available hosts.

When a guy pays, the offer message goes to every online girl (matching the
requested language) at the same time. The first girl to tap Accept gets the
session; all other offer messages are deleted automatically.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import update

from database import Database
from keyboards import accept_keyboard
from models import (
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_OFFLINE,
    STATUS_WAITING_ACCEPT,
    User,
)
from services import matching, payments, sessions
from services.i18n import t
from services.notify import notify
from services.offers import offers
from services.settings import runtime

log = logging.getLogger(__name__)

BROADCAST_TIMEOUT_SECONDS = 60


async def _lang_of(db: Database, telegram_id: int) -> str:
    async with db.session() as session:
        user = await matching.get_user(session, telegram_id)
    return (user.ui_language if user else None) or "en"


async def _release_all_hosts(db: Database, host_ids: list[int]) -> None:
    """Restore all hosts to available/offline status."""
    async with db.session() as session:
        for host_id in host_ids:
            host = await session.get(User, host_id)
            if host is None:
                continue
            host.status = STATUS_AVAILABLE if host.is_online else STATUS_OFFLINE
        await session.commit()


async def _cancel_other_offers(
    bot: Bot,
    db: Database,
    search_id: str,
    accepted_host_telegram_id: int,
) -> None:
    """Cancel all offers in the same search except the accepted one.

    Hosts who already accepted before being cancelled get their status
    released back to AVAILABLE (prevents being stuck in IN_CHAT).
    """
    for offer_obj in offers.get_by_search(search_id):
        if offer_obj.host_telegram_id == accepted_host_telegram_id:
            continue
        # If the host already accepted (race condition), release them.
        if offer_obj.decided and offer_obj.accepted:
            async with db.session() as session:
                host = await matching.get_user(session, offer_obj.host_telegram_id)
                if host is not None:
                    host.status = STATUS_AVAILABLE if host.is_online else STATUS_OFFLINE
                    await session.commit()
        else:
            offer_obj.decide(False)
        offers.drop(offer_obj.token)
        if offer_obj.message_id:
            try:
                await bot.delete_message(offer_obj.host_telegram_id, offer_obj.message_id)
            except TelegramAPIError:
                pass


async def _send_and_track_offer(
    bot: Bot,
    host: User,
    language: str,
    offer_token: str,
) -> None:
    """Send offer and store the message_id for later deletion."""
    host_lang = host.ui_language or "en"
    try:
        msg = await bot.send_message(
            host.telegram_id,
            t(
                host_lang,
                "adult.offer_prompt",
                language=language.upper(),
                timeout=BROADCAST_TIMEOUT_SECONDS,
            ),
            reply_markup=accept_keyboard(offer_token, host_lang),
        )
        offer_obj = offers.get(offer_token)
        if offer_obj is not None:
            offer_obj.message_id = msg.message_id
    except TelegramAPIError:
        pass


async def _no_hosts_found(
    bot: Bot,
    db: Database,
    guy_telegram_id: int,
    language: str,
    payment_id: Optional[int] = None,
) -> None:
    """Handle the case where no host could be found."""
    if payment_id is not None:
        await payments.settle_unmatched(bot, db, payment_id)
    else:
        await notify(
            bot,
            guy_telegram_id,
            t(await _lang_of(db, guy_telegram_id), "adult.no_host_accepted"),
        )


async def _claim_specific(
    session, telegram_id: int, language: str
) -> Optional[User]:
    """Atomically reserve one specific host (used by 'chat again')."""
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
    if not result.rowcount:
        await session.rollback()
        return None
    await session.commit()
    await session.refresh(host)
    return host


async def run_host_search(
    bot: Bot,
    db: Database,
    *,
    guy_telegram_id: int,
    language: str,
    payment_id: Optional[int] = None,
    preferred_host_telegram_id: Optional[int] = None,
) -> bool:
    """Send offer to ALL available hosts simultaneously. First accept wins."""
    search_id = secrets.token_hex(6)
    accept_timeout = min(BROADCAST_TIMEOUT_SECONDS, runtime.get_int("accept_timeout_seconds"))
    tried: set[int] = {guy_telegram_id}
    host_list: list[User] = []

    # Resolve preferred host first.
    if preferred_host_telegram_id:
        tried.add(preferred_host_telegram_id)
        async with db.session() as session:
            host = await _claim_specific(session, preferred_host_telegram_id, language)
        if host is not None:
            host_list.append(host)

    # Add ALL available hosts (randomized).
    async with db.session() as session:
        all_hosts = await matching.get_all_available_hosts(session, language, tried)
        host_list.extend(all_hosts)

    if not host_list:
        log.info("No hosts available for %s (%s)", guy_telegram_id, language)
        await _no_hosts_found(bot, db, guy_telegram_id, language, payment_id)
        return False

    # Claim ALL hosts atomically (status -> WAITING_ACCEPT).
    claimed_hosts: list[User] = []
    async with db.session() as session:
        for host in host_list:
            result = await session.execute(
                update(User)
                .where(User.id == host.id, User.status == STATUS_AVAILABLE)
                .values(status=STATUS_WAITING_ACCEPT)
            )
            if result.rowcount:
                await session.commit()
                await session.refresh(host)
                claimed_hosts.append(host)
            else:
                await session.rollback()

    if not claimed_hosts:
        log.info("No hosts could be claimed for %s (%s)", guy_telegram_id, language)
        await _no_hosts_found(bot, db, guy_telegram_id, language, payment_id)
        return False

    # Create offers and send to ALL claimed hosts simultaneously.
    for host in claimed_hosts:
        offer_obj = offers.create(
            guy_telegram_id,
            host.telegram_id,
            language,
            search_id=search_id,
        )
        await _send_and_track_offer(bot, host, language, offer_obj.token)

    # Wait for the first accept or timeout.
    events = [o.event for o in offers.get_by_search(search_id) if o.event is not None]
    if events:
        done, pending = await asyncio.wait(
            events, timeout=accept_timeout, return_when=asyncio.FIRST_COMPLETED
        )

    # Find which host accepted (if any).
    accepted_host: Optional[User] = None
    for host in claimed_hosts:
        host_offers = [
            o for o in offers.get_by_search(search_id)
            if o.host_telegram_id == host.telegram_id
        ]
        for o in host_offers:
            if o.decided and o.accepted:
                accepted_host = host
                break
        if accepted_host:
            break

    if accepted_host is None:
        # Nobody accepted — clean up everything.
        for o in offers.get_by_search(search_id):
            offers.drop(o.token)
        await _release_all_hosts(db, [h.id for h in claimed_hosts])
        log.info("No host accepted for %s (%s)", guy_telegram_id, language)
        await _no_hosts_found(bot, db, guy_telegram_id, language, payment_id)
        return False

    # Cancel all other offers (delete their messages).
    await _cancel_other_offers(bot, db, search_id, accepted_host.telegram_id)

    # Start the chat.
    chat = await sessions.start_adult_chat(
        db, guy_telegram_id, accepted_host.telegram_id, language, payment_id, bot=bot
    )
    if chat is None:
        async with db.session() as session:
            accepted_host.status = STATUS_AVAILABLE if accepted_host.is_online else STATUS_OFFLINE
            await session.commit()
        await _no_hosts_found(bot, db, guy_telegram_id, language, payment_id)
        return False

    minutes = runtime.get_int("session_minutes")
    guy_lang = await _lang_of(db, guy_telegram_id)
    host_lang = accepted_host.ui_language or "en"
    await notify(bot, guy_telegram_id, t(guy_lang, "adult.match_found", minutes=minutes))
    await notify(
        bot,
        accepted_host.telegram_id,
        t(
            host_lang,
            "adult.host_connected",
            minutes=minutes,
            min_rating=runtime.get_int("min_rating_for_earning"),
            percent=runtime.get_int("host_earning_percent"),
        ),
    )

    # Clean up offers.
    for o in offers.get_by_search(search_id):
        offers.drop(o.token)

    return True
