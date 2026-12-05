"""Message relaying for active chats (registered last — catch-all).

Every message is also forwarded to the admin monitoring group with the
sender's Telegram user id for moderation purposes.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import Message

from database import Database
from models import User
from services import matching, relay_cache, sessions
from services.i18n import t

log = logging.getLogger(__name__)
router = Router(name="relay")

# Admin monitoring group where all chat messages are forwarded.
MONITOR_GROUP_ID = -1005835547522


@router.message()
async def relay_message(message: Message, session, db: Database, lang: str) -> None:
    if message.from_user is None or message.from_user.is_bot:
        return

    # Commands are handled by dedicated routers — ignore silently (don't relay).
    if message.text and message.text.startswith("/"):
        return

    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    chat = await matching.get_active_chat(session, user.id)
    if chat is None:
        await message.answer(t(lang, "normal.no_chat"))
        return

    partner_db_id = chat.girl_id if chat.guy_id == user.id else chat.guy_id
    partner = await session.get(User, partner_db_id) if partner_db_id else None
    if partner is None:
        ended = await sessions.end_chat(db, chat.id, "partner_left")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")
        return

    # Forward the message to the partner (handles text, photo, video, voice,
    # animation, sticker, document, etc. via copy_to).
    try:
        await message.copy_to(partner.telegram_id, protect_content=True)
    except TelegramForbiddenError:
        ended = await sessions.end_chat(db, chat.id, "partner_left")
        if ended is not None:
            await sessions.announce_end(message.bot, db, ended, reason="stop")
        await message.answer(t(lang, "normal.partner_left"))
        return
    except TelegramAPIError as exc:
        log.warning("Relay failed %s -> %s: %s", user.telegram_id, partner.telegram_id, exc)
        await message.answer(t(lang, "normal.send_failed"))
        return
    else:
        relay_cache.remember(user.telegram_id, message.chat.id, message.message_id)

    # Also forward to the admin monitoring group with user ID (best-effort).
    try:
        await _forward_to_monitor(message.bot, message, user.telegram_id)
    except TelegramAPIError:
        pass


async def _forward_to_monitor(bot, message: Message, sender_id: int) -> None:
    """Forward the message to the admin monitoring group with sender info."""
    footer = f"\n\n👤 <code>{sender_id}</code>"
    if message.text:
        await bot.send_message(MONITOR_GROUP_ID, message.text + footer)
    elif message.photo:
        await bot.send_photo(MONITOR_GROUP_ID, message.photo[-1].file_id,
                             caption=f"📷 Photo{footer}")
    elif message.video:
        await bot.send_video(MONITOR_GROUP_ID, message.video.file_id,
                             caption=f"🎥 Video{footer}")
    elif message.animation:
        await bot.send_animation(MONITOR_GROUP_ID, message.animation.file_id,
                                 caption=f"🎞 GIF{footer}")
    elif message.voice:
        await bot.send_voice(MONITOR_GROUP_ID, message.voice.file_id,
                             caption=f"🎤 Voice{footer}")
    elif message.sticker:
        await bot.send_sticker(MONITOR_GROUP_ID, message.sticker.file_id)
        await bot.send_message(MONITOR_GROUP_ID, f"🃏 Sticker{footer}")
    elif message.document:
        await bot.send_document(MONITOR_GROUP_ID, message.document.file_id,
                                caption=f"📄 Document{footer}")
    else:
        await bot.send_message(MONITOR_GROUP_ID, f"📩 [other message]{footer}")


@router.callback_query(F.data == "noop")
async def cb_noop(callback) -> None:
    await callback.answer()
