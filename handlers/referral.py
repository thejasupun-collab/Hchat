"""Referral section: invite link, milestones and progress."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from handlers.start import get_or_create_user
from keyboards import referral_keyboard
from services import referrals
from services.i18n import t

log = logging.getLogger(__name__)
router = Router(name="referral")


async def _send_referral(message: Message, session, bot, user, lang: str) -> None:
    data = await referrals.summary(session, user)
    link = await referrals.invite_link_for(bot, user)
    await message.answer(
        t(
            lang,
            "referral.text",
            link=link,
            count=data["count"],
            every=data["every"],
            credits=data["per_milestone"],
            next_in=data["next_in"],
            spend=data["spend"],
            target=data["target"],
            spend_reward=data["spend_reward"],
            rewards=data["rewards"],
        ),
        reply_markup=referral_keyboard(lang),
    )


@router.callback_query(F.data == "menu:referral")
async def cb_referral(callback: CallbackQuery, session, bot, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()
    await _send_referral(callback.message, session, bot, user, lang)


@router.message(Command("referral"))
async def cmd_referral(message: Message, session, bot, lang: str) -> None:
    user = await get_or_create_user(session, message.from_user)
    await _send_referral(message, session, bot, user, lang)
