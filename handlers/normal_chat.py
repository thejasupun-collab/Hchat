"""Free anonymous chat: queue, match and the shared search helper."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from database import Database
from models import CHAT_NORMAL, User
from services import matching, sessions
from services.i18n import t
from services.notify import notify
from services.settings import runtime
from services.tasks import spawn

log = logging.getLogger(__name__)
router = Router(name="normal")

# How many times we retry matching for a queued user before giving up.
MAX_RETRIES = 20
RETRY_DELAY_SECONDS = 3


async def _retry_search(
    bot: Bot, db: Database, user: User, lang: str
) -> None:
    """Keep trying to find a partner for a queued user at intervals.
    Uses its own database sessions (the caller's session may expire)."""
    for attempt in range(1, MAX_RETRIES + 1):
        await asyncio.sleep(RETRY_DELAY_SECONDS)

        async with db.session() as retry_session:
            # Reload user to get fresh state.
            fresh = await matching.get_user(retry_session, user.telegram_id)
            if fresh is None:
                return
            if fresh.status == matching.STATUS_IN_CHAT:
                return  # Already matched by the other side.
            if not await matching.is_queued(retry_session, fresh.id):
                return  # Was dequeued (e.g. /cancel).

            chat = await matching.find_normal_partner(retry_session, fresh)
            if chat is not None:
                partner = (
                    await retry_session.get(User, chat.girl_id)
                    if chat.girl_id else None
                )
                await notify(bot, fresh.telegram_id, t(lang, "normal.matched"))
                if partner is not None and partner.telegram_id != fresh.telegram_id:
                    await notify(
                        bot, partner.telegram_id,
                        t(partner.ui_language, "normal.matched"),
                    )
                return

        # On the 5th, 10th, 15th... attempt send a "still looking" reminder.
        if attempt % 5 == 0:
            await notify(bot, user.telegram_id, t(lang, "normal.retrying"))


async def start_normal_search(
    bot: Bot, session, db: Database, user: User, lang: str
) -> bool:
    """Enqueue the user and try to pair them immediately. True when matched.

    Normal chat is open to everyone — role and ``is_online`` are irrelevant
    here (that flag only drives the 18+ host pool), so any waiter is a valid
    partner.

    NOTE: Callers MUST ensure the user is not already in a chat or queue
    before calling this function. See ``cb_normal_chat`` for the guard.
    """
    # 1. Already waiting? Just remind them — no duplicate queue row.
    if await matching.is_queued(session, user.id):
        await notify(bot, user.telegram_id, t(lang, "normal.searching"))
        return False

    # 2. Join the queue and commit before looking for a partner.
    await matching.enqueue(session, user, CHAT_NORMAL, user.language or "en")
    await session.commit()

    # 3. Match: deletes both queue rows, creates the chat and commits.
    chat = await matching.find_normal_partner(session, user)
    if chat is None:
        # Lost a simultaneous race? Then the chat already exists — use it.
        chat = await matching.get_active_chat(session, user.id)
    if chat is None:
        await notify(bot, user.telegram_id, t(lang, "normal.searching"))
        # Spawn a background retry so they don't wait forever.
        spawn(_retry_search(bot, db, user, lang), name=f"retry-{user.telegram_id}")
        return False

    # 4. Tell both sides they are connected.
    partner = await session.get(User, chat.girl_id) if chat.girl_id else None
    await notify(bot, user.telegram_id, t(lang, "normal.matched"))
    if partner is not None and partner.telegram_id != user.telegram_id:
        await notify(
            bot, partner.telegram_id, t(partner.ui_language, "normal.matched")
        )
    return True


@router.callback_query(F.data == "chat:normal")
async def cb_normal_chat(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    if not runtime.get_bool("normal_chat_enabled"):
        await callback.answer(t(lang, "normal.disabled"), show_alert=True)
        return

    from handlers.start import get_or_create_user  # local import avoids a cycle

    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()

    # --- Strict guard: reject if already in a chat or in the queue ---
    queued = await matching.is_queued(session, user.id)
    active_chat = await matching.get_active_chat(session, user.id)

    if queued or active_chat is not None:
        await notify(
            callback.bot,
            user.telegram_id,
            t(lang, "normal.already_in_chat"),
        )
        return

    # Clear any stuck FSM state before starting a new search.
    await state.clear()

    await start_normal_search(callback.bot, session, db, user, lang)
