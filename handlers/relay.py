"""Message relaying for active chats (registered last — catch-all)."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import Message

from database import Database
from models import User
from services import matching, relay_cache, sessions
from services.i18n import t

log = logging.getLogger(__name__)
router = Router(name="relay")


@router.message()
async def relay_message(message: Message, session, db: Database, lang: str) -> None:
    if message.from_user is None or message.from_user.is_bot:
        return

    # Commands are handled by dedicated routers; anything left is unknown.
    if message.text and message.text.startswith("/"):
        await message.answer(t(lang, "common.unknown_command"))
        return

    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    chat = await matching.get_active_chat(session, user.id)
    if chat is None:
        await message.answer(t(lang, "normal.no_chat"))
        return

    partner_db_id = chat.girl_id if chat.guy_id == user.id else chat.guy_id
    partner = await session.get(User, partner_db_id) if partner_db_id else None
    if partner is None:
        ended = await sessions.end_chat(db, chat.id, "partner_left")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")
        return

    try:
        await message.copy_to(partner.telegram_id, protect_content=True)
    except TelegramForbiddenError:
        ended = await sessions.end_chat(db, chat.id, "partner_left")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")
        await message.answer(t(lang, "normal.partner_left"))
    except TelegramAPIError as exc:
        log.warning("Relay failed %s -> %s: %s", user.telegram_id, partner.telegram_id, exc)
        await message.answer(t(lang, "normal.send_failed"))
    else:
        relay_cache.remember(user.telegram_id, message.chat.id, message.message_id)


@router.callback_query(F.data == "noop")
async def cb_noop(callback) -> None:
    await callback.answer()
