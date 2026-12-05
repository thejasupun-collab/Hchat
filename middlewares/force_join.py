"""Force-join middleware: blocks users who haven't joined the required channel."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, TelegramObject
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import is_admin

log = logging.getLogger(__name__)


class ForceJoinMiddleware(BaseMiddleware):
    """Require users to join @hiddenchatlk before using the bot."""

    CHANNEL = "@hiddenchatlk"
    JOIN_URL = "https://t.me/hiddenchatlk"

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

        # Admin bypass
        if is_admin(user.id):
            return await handler(event, data)

        try:
            member = await bot.get_chat_member(chat_id=self.CHANNEL, user_id=user.id)
            status = str(member.status)
            if status in ("left", "kicked"):
                await _send_join_prompt(event)
                return None
        except Exception:
            log.warning("Failed to check membership for user %s in %s", user.id, self.CHANNEL)
            await _send_join_prompt(event)
            return None

        return await handler(event, data)


async def _send_join_prompt(event: TelegramObject) -> None:
    text = "🚨 Join our channel!"
    builder = InlineKeyboardBuilder()
    builder.button(text="📢 Join Channel", url="https://t.me/hiddenchatlk")
    markup: InlineKeyboardMarkup = builder.as_markup()

    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup)
    elif isinstance(event, CallbackQuery):
        await event.answer(text[:100], show_alert=True)
        try:
            await event.message.answer(text, reply_markup=markup)
        except Exception:
            pass
