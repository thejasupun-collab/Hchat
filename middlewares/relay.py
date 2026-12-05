"""Message relay middleware: forwards non-command messages to active chat partners."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import Message, TelegramObject

from models import User
from services import matching
from services.settings import runtime

log = logging.getLogger(__name__)


class RelayMiddleware(BaseMiddleware):
    """Forward every non-command message to the active-chat partner.

    Registered as an OUTER message middleware (see ``main.py``) so it runs for
    *every* message type — text, photo, video, voice, sticker, document,
    animation — even when no router handler matches. Because it is registered
    after ``ForceJoinMiddleware`` it only runs once the force-join gate passes.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message):
            try:
                relayed = await self._maybe_relay(event, data)
            except Exception:  # never let a relay error crash the update
                log.exception("Relay middleware failed")
                relayed = False
            if relayed:
                return None  # handled — stop the handler chain

        return await handler(event, data)

    async def _maybe_relay(
        self, message: Message, data: dict[str, Any]
    ) -> bool:
        if message.from_user is None or message.from_user.is_bot:
            return False
        # Commands keep their dedicated handlers.
        if message.text and message.text.startswith("/"):
            return False
        # Payment updates are handled by the adult flow.
        if message.successful_payment is not None:
            return False

        session = data.get("session")
        bot = data.get("bot")
        user_row = data.get("user_row")
        if session is None or bot is None or user_row is None:
            return False

        chat = await matching.get_active_chat(session, user_row.id)
        if chat is None:
            return False

        # Mirror every in-chat message (text + media) into the moderation group.
        await _mirror_to_log(bot, message)

        partner_db_id = chat.girl_id if chat.guy_id == user_row.id else chat.guy_id
        if partner_db_id is None:
            return False

        partner = await session.get(User, partner_db_id)
        if partner is None or partner.telegram_id == user_row.telegram_id:
            return False

        try:
            await message.copy_to(partner.telegram_id, protect_content=True)
        except TelegramForbiddenError:
            log.info("Partner %s blocked the bot", partner.telegram_id)
        except TelegramAPIError as exc:
            log.warning(
                "Relay failed %s -> %s: %s",
                user_row.telegram_id,
                partner.telegram_id,
                exc,
            )
        return True


async def _mirror_to_log(bot: Bot, message: Message) -> None:
    """Copy a relayed message (text + media) into the configured log group.

    Best effort: any failure is logged and swallowed so a misconfigured or
    unreachable group can never break the actual chat. The group id lives in
    the ``log_chat_id`` runtime setting (admin panel → Ops → 📥 Chat log group).
    """
    raw = runtime.get_str("log_chat_id").strip()
    if not raw:
        return
    try:
        chat_id = int(raw)
    except ValueError:
        log.warning("Invalid log_chat_id setting: %r", raw)
        return

    who = message.from_user.id if message.from_user else "?"
    header = f"👤 <code>{who}</code> · 💬 chat <code>{message.chat.id}</code>"
    try:
        await bot.send_message(chat_id, header)
        await bot.copy_message(
            chat_id=chat_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
    except TelegramAPIError as exc:
        log.warning("Log-group mirror to %s failed: %s", chat_id, exc)
