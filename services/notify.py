"""Safe outbound messaging helpers (never let a blocked user crash a flow)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup

from config import settings

log = logging.getLogger(__name__)


async def notify(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    **kwargs: Any,
) -> bool:
    """Send a message and swallow Telegram errors; returns success flag."""
    try:
        await bot.send_message(chat_id, text, reply_markup=reply_markup, **kwargs)
        return True
    except TelegramAPIError as exc:
        log.info("Could not deliver message to %s: %s", chat_id, exc)
        return False


async def notify_admins(
    bot: Bot,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> None:
    for admin_id in settings.admin_ids:
        await notify(bot, admin_id, text, reply_markup=reply_markup)
