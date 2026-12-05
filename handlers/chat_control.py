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

    # 1. End the active chat first (if any) — end_chat opens its own session.
    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")

    # 2. Always clear MatchQueue for this user (covers the case where user was
    #    queued but not yet in a chat).
    await matching.dequeue(session, user.id)

    # 3. Clear FSM state so the user isn't stuck in any wizard.
    await state.clear()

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

    # End active chat if any.
    chat = await matching.get_active_chat(session, user.id)
    if chat is not None:
        ended = await sessions.end_chat(db, chat.id, "stop")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")

    # Always dequeue first (covers the case where user was in queue but not in chat).
    await matching.dequeue(session, user.id)

    await start_normal_search(message.bot, session, db, user, lang)
