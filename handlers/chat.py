"""Chat matching and control: Normal Chat, /stop, Next/Stop inline buttons."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database import Database
from handlers.start import get_or_create_user
from models import CHAT_NORMAL, STATUS_IN_CHAT, User
from services import matching, sessions
from services.i18n import t
from services.notify import notify
from services.settings import runtime
from services.tasks import spawn

log = logging.getLogger(__name__)
router = Router(name="chat")

MAX_RETRIES = 20
RETRY_DELAY_SECONDS = 3


def _active_chat_keyboard(lang: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⏹ Stop", callback_data="chat:stop")
    builder.button(text="⏭ Next", callback_data="chat:next")
    builder.adjust(2)
    return builder.as_markup()


async def _notify_matched(bot: Bot, user: User, partner: User) -> None:
    await notify(
        bot, user.telegram_id, t(user.ui_language or "en", "normal.matched"),
        reply_markup=_active_chat_keyboard(user.ui_language or "en"),
    )
    if partner.telegram_id != user.telegram_id:
        await notify(
            bot, partner.telegram_id, t(partner.ui_language or "en", "normal.matched"),
            reply_markup=_active_chat_keyboard(partner.ui_language or "en"),
        )


async def _try_match(
    bot: Bot, session, db: Database, user: User, lang: str
) -> bool:
    """Enqueue and try to find a partner immediately. Returns True on match."""
    if await matching.is_queued(session, user.id):
        await notify(bot, user.telegram_id, t(lang, "normal.searching"))
        return False

    await matching.enqueue(session, user, CHAT_NORMAL, user.language or "en")

    chat = await matching.find_normal_partner(session, user)
    if chat is None:
        chat = await matching.get_active_chat(session, user.id)

    if chat is None:
        await notify(bot, user.telegram_id, t(lang, "normal.searching"))
        spawn(_retry_search(bot, db, user, lang), name=f"retry-{user.telegram_id}")
        return False

    partner = await session.get(User, chat.girl_id) if chat.girl_id else None
    if partner is not None:
        await _notify_matched(bot, user, partner)
    else:
        await notify(
            bot, user.telegram_id, t(lang, "normal.matched"),
            reply_markup=_active_chat_keyboard(lang),
        )
    return True


async def _retry_search(bot: Bot, db: Database, user: User, lang: str) -> None:
    for attempt in range(1, MAX_RETRIES + 1):
        await asyncio.sleep(RETRY_DELAY_SECONDS)

        async with db.session() as retry_session:
            fresh = await matching.get_user(retry_session, user.telegram_id)
            if fresh is None or fresh.status == STATUS_IN_CHAT:
                return
            if not await matching.is_queued(retry_session, fresh.id):
                return

            chat = await matching.find_normal_partner(retry_session, fresh)
            if chat is not None:
                partner = await retry_session.get(User, chat.girl_id) if chat.girl_id else None
                if partner is not None:
                    await _notify_matched(bot, fresh, partner)
                else:
                    await notify(bot, fresh.telegram_id, t(lang, "normal.matched"))
                return

        if attempt % 5 == 0:
            await notify(bot, user.telegram_id, t(lang, "normal.retrying"))


# Public alias kept for scripts/smoke_test.py and any external callers.
start_normal_search = _try_match


# ------------------------------------------------------------------ Normal Chat
@router.callback_query(F.data == "chat:normal")
async def cb_normal_chat(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    if not runtime.get_bool("normal_chat_enabled"):
        await callback.answer(t(lang, "normal.disabled"), show_alert=True)
        return

    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()

    active = await matching.get_active_chat(session, user.id)
    if active is not None:
        await callback.message.answer(t(lang, "normal.already_in_chat"))
        return

    await state.clear()
    await _try_match(callback.bot, session, db, user, lang)


# ------------------------------------------------------------------ /stop
@router.message(Command("stop"))
async def cmd_stop(
    message: Message, session, state: FSMContext, db: Database, lang: str
) -> None:
    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")

    await matching.dequeue(session, user.id)
    await state.clear()
    await message.answer(t(lang, "chat.stopped"))


@router.callback_query(F.data == "chat:stop")
async def cb_stop(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    user = await matching.get_user(session, callback.from_user.id)
    if user is None:
        await callback.answer(t(lang, "normal.need_start"), show_alert=True)
        return

    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(callback.bot, db, ended, reason="stop")

    await matching.dequeue(session, user.id)
    await state.clear()
    await callback.answer(t(lang, "chat.stopped"))
    await callback.message.answer(t(lang, "chat.stopped"))


# ------------------------------------------------------------------ /next
@router.message(Command("next"))
async def cmd_next(
    message: Message, session, state: FSMContext, db: Database, lang: str
) -> None:
    await state.clear()
    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")

    await matching.dequeue(session, user.id)
    await _try_match(message.bot, session, db, user, lang)


@router.callback_query(F.data == "chat:next")
async def cb_next(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    user = await matching.get_user(session, callback.from_user.id)
    if user is None:
        await callback.answer(t(lang, "normal.need_start"), show_alert=True)
        return

    await state.clear()

    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(callback.bot, db, ended, reason="stop")

    await matching.dequeue(session, user.id)
    await callback.answer(t(lang, "chat.stopped"))
    await callback.message.answer(t(lang, "chat.stopped"))
    await _try_match(callback.bot, session, db, user, lang)
