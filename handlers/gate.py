"""Channel membership gate: the “✅ I joined” button."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery

from handlers.start import get_or_create_user, send_onboarding
from services import membership
from services.i18n import t

log = logging.getLogger(__name__)
router = Router(name="gate")


@router.callback_query(F.data == "gate:check")
async def cb_gate_check(callback: CallbackQuery, session, lang: str) -> None:
    ok = await membership.is_member(callback.bot, callback.from_user.id, force=True)
    if ok is False:
        await callback.answer(t(lang, "gate.not_yet"), show_alert=True)
        return

    await callback.answer(t(lang, "gate.ok"))
    user = await get_or_create_user(session, callback.from_user)
    await send_onboarding(callback.message, user, lang)
