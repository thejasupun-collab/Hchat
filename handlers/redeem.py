"""Redeem codes entered by users."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from handlers.start import get_or_create_user
from keyboards import cancel_keyboard
from services import redeem
from services.i18n import t
from services.settings import runtime
from states import RedeemFlow

log = logging.getLogger(__name__)
router = Router(name="redeem")

_STATUS_KEYS = {
    redeem.STATUS_NOT_FOUND: "redeem.not_found",
    redeem.STATUS_INACTIVE: "redeem.inactive",
    redeem.STATUS_EXPIRED: "redeem.expired",
    redeem.STATUS_EXHAUSTED: "redeem.exhausted",
    redeem.STATUS_USED: "redeem.used",
}


@router.callback_query(F.data == "menu:redeem")
async def cb_redeem_prompt(
    callback: CallbackQuery, state: FSMContext, lang: str
) -> None:
    if not runtime.get_bool("redeem_enabled"):
        await callback.answer(t(lang, "redeem.disabled"), show_alert=True)
        return

    await state.set_state(RedeemFlow.waiting_code)
    await callback.answer()
    await callback.message.answer(
        t(lang, "redeem.prompt"), reply_markup=cancel_keyboard(lang)
    )


@router.message(Command("redeem"))
async def cmd_redeem(message: Message, state: FSMContext, lang: str) -> None:
    if not runtime.get_bool("redeem_enabled"):
        await message.answer(t(lang, "redeem.disabled"))
        return
    await state.set_state(RedeemFlow.waiting_code)
    await message.answer(
        t(lang, "redeem.prompt"), reply_markup=cancel_keyboard(lang)
    )


@router.message(RedeemFlow.waiting_code, F.text)
async def handle_redeem_code(
    message: Message, session, state: FSMContext, lang: str
) -> None:
    user = await get_or_create_user(session, message.from_user)
    status, credits = await redeem.redeem(session, user, message.text or "")
    await state.clear()

    if status == redeem.STATUS_OK:
        await message.answer(
            t(lang, "redeem.ok", credits=credits, balance=user.credits)
        )
        return
    await message.answer(t(lang, _STATUS_KEYS.get(status, "redeem.not_found")))
