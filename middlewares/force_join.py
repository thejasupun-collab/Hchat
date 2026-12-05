"""Force-join middleware: require users to join the channel before using the bot."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
    PreCheckoutQuery,
    TelegramObject,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import is_admin

log = logging.getLogger(__name__)

CHANNEL = "@hiddenchatlk"
JOIN_URL = "https://t.me/hiddenchatlk"


class ForceJoinMiddleware(BaseMiddleware):
    """Require users to join ``@hiddenchatlk`` before using the bot.

    Admins always pass. The membership check FAILS OPEN on unexpected errors
    (for example the bot is not an admin of the channel) so a misconfiguration
    cannot brick the whole bot — only a *confirmed* ``left``/``kicked`` status
    blocks the user. The “✅ I joined” button and in-flight payments always pass.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        bot = data.get("bot")
        user = data.get("event_from_user") or getattr(event, "from_user", None)
        if bot is None or user is None or user.is_bot:
            return await handler(event, data)

        # Admin bypass.
        if is_admin(user.id):
            return await handler(event, data)

        # Never block the gate button or a payment that is already in flight.
        if isinstance(event, CallbackQuery) and (event.data or "") == "gate:check":
            return await handler(event, data)
        if isinstance(event, PreCheckoutQuery):
            return await handler(event, data)
        if isinstance(event, Message) and event.successful_payment is not None:
            return await handler(event, data)

        try:
            member = await bot.get_chat_member(chat_id=CHANNEL, user_id=user.id)
            status = str(member.status)
        except TelegramAPIError as exc:
            log.error(
                "Membership check failed for %s in %s (%s) — failing OPEN. "
                "Make sure the bot is an admin of the channel.",
                user.id,
                CHANNEL,
                exc,
            )
            return await handler(event, data)

        if status in ("left", "kicked"):
            await _send_join_prompt(event)
            return None

        return await handler(event, data)


async def _send_join_prompt(event: TelegramObject) -> None:
    """Send the join prompt with a channel link and a re-check button."""
    text = "🚨 Join our channel!"

    builder = InlineKeyboardBuilder()
    builder.button(text="📢 Join Channel", url=JOIN_URL)
    builder.button(text="✅ I joined", callback_data="gate:check")
    builder.adjust(1)
    markup: InlineKeyboardMarkup = builder.as_markup()

    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup)
    elif isinstance(event, CallbackQuery):
        await event.answer(text[:100], show_alert=True)
        try:
            await event.message.answer(text, reply_markup=markup)
        except Exception:
            pass
