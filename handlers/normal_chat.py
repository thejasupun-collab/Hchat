"""Free anonymous chat: queue, match and the shared search helper."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery

from database import Database
from models import CHAT_NORMAL, User
from services import matching
from services.i18n import t
from services.settings import runtime

log = logging.getLogger(__name__)
router = Router(name="normal")


async def start_normal_search(
    bot: Bot, session, db: Database, user: User, lang: str
) -> bool:
    """Enqueue the user and try to pair them immediately. True when matched."""
    active = await matching.get_active_chat(session, user.id)
    if active is not None:
        await bot.send_message(user.telegram_id, t(lang, "normal.already_in_chat"))
        return False

    await matching.enqueue(session, user, CHAT_NORMAL, user.language or "en")
    chat = await matching.find_normal_partner(session, user)

    if chat is None:
        await bot.send_message(user.telegram_id, t(lang, "normal.searching"))
        return False

    partner = await session.get(User, chat.girl_id)
    await bot.send_message(user.telegram_id, t(lang, "normal.matched"))
    if partner is not None and partner.telegram_id != user.telegram_id:
        await bot.send_message(
            partner.telegram_id, t(partner.ui_language, "normal.matched")
        )
    return True


@router.callback_query(F.data == "chat:normal")
async def cb_normal_chat(
    callback: CallbackQuery, session, db: Database, lang: str
) -> None:
    if not runtime.get_bool("normal_chat_enabled"):
        await callback.answer(t(lang, "normal.disabled"), show_alert=True)
        return

    from handlers.start import get_or_create_user  # local import avoids a cycle

    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()
    await start_normal_search(callback.bot, session, db, user, lang)
