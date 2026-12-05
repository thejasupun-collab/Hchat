"""Chat control commands: /stop and /next (normal and adult chats)."""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from database import Database
from services import matching, sessions
from services.i18n import t

log = logging.getLogger(__name__)
router = Router(name="chat_control")


@router.message(Command("stop"))
async def cmd_stop(
    message: Message, session, state: FSMContext, db: Database, lang: str
) -> None:
    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    # Always clear FSM state first.
    await state.clear()

    # Always dequeue from MatchQueue regardless of active chat status.
    await matching.dequeue(session, user.id)

    chat = await matching.get_active_chat(session, user.id)
    if chat is None:
        await message.answer(t(lang, "chat.none"))
        return

    ended = await sessions.end_chat(db, chat.id, "stop")
    if ended is not None:
        await sessions.announce_end(message.bot, db, ended, reason="stop")
    await message.answer(t(lang, "chat.stopped"))


@router.message(Command("next"))
async def cmd_next(
    message: Message, session, state: FSMContext, db: Database, lang: str
) -> None:
    from handlers.normal_chat import start_normal_search

    # Always clear FSM state so a stuck state never blocks the next action.
    await state.clear()

    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    # Always dequeue first (covers the case where user was in queue but not in chat).
    await matching.dequeue(session, user.id)

    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")

    await start_normal_search(message.bot, session, db, user, lang)
