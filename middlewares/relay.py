"""Message relay middleware: forwards non-command messages to active chat partners."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import Message, TelegramObject

from models import User
from services import matching

log = logging.getLogger(__name__)


class RelayMiddleware(BaseMiddleware):
    """Relay all non-command, non-payment messages to the active-chat partner."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message):
            return await handler(event, data)

        # Skip commands and payment confirmations
        if event.text and event.text.startswith("/"):
            return await handler(event, data)
        if event.successful_payment is not None:
            return await handler(event, data)

        session = data.get("session")
        bot = data.get("bot")
        user_row = data.get("user_row")

        if not all((session, bot, user_row)):
            return await handler(event, data)

        chat = await matching.get_active_chat(session, user_row.id)
        if chat is None:
            return await handler(event, data)

        partner_db_id = chat.girl_id if chat.guy_id == user_row.id else chat.guy_id
        if partner_db_id is None:
            return await handler(event, data)

        partner = await session.get(User, partner_db_id)
        if partner is None:
            return await handler(event, data)

        try:
            await event.copy_to(partner.telegram_id, protect_content=True)
        except TelegramForbiddenError:
            log.info("Partner %s blocked the bot", partner.telegram_id)
        except TelegramAPIError as exc:
            log.warning("Relay failed %s -> %s: %s", user_row.telegram_id, partner.telegram_id, exc)

        return None
