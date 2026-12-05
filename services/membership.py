"""Forced channel membership checks.

The bot must be an **administrator** of the configured channel, otherwise
Telegram refuses ``getChatMember`` and the gate fails open (nobody is blocked).
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from services.settings import runtime

log = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 300
_OK_STATUSES = {"creator", "administrator", "member"}

# user_id -> (is_member, expires_at). ``None`` means "check failed" (fail-open).
_cache: dict[int, tuple[Optional[bool], float]] = {}


def channel_ref() -> str:
    raw = (runtime.get_str("required_channel") or "").strip()
    if raw.startswith("https://t.me/"):
        raw = "@" + raw.rstrip("/").rsplit("/", 1)[-1]
    return raw or "@hiddenchatlk"


def channel_url() -> str:
    ref = channel_ref()
    return f"https://t.me/{ref.lstrip('@')}"


def enabled() -> bool:
    return runtime.get_bool("force_join_enabled")


def invalidate(user_id: Optional[int] = None) -> None:
    if user_id is None:
        _cache.clear()
    else:
        _cache.pop(user_id, None)


async def is_member(bot: Bot, user_id: int, *, force: bool = False) -> Optional[bool]:
    """``True``/``False``, or ``None`` when the check itself failed."""
    if not enabled():
        return True

    if not force:
        cached = _cache.get(user_id)
        if cached is not None and cached[1] > time.monotonic():
            return cached[0]

    try:
        member = await bot.get_chat_member(chat_id=channel_ref(), user_id=user_id)
    except TelegramAPIError as exc:
        log.warning(
            "Channel check failed for %s in %s: %s", user_id, channel_ref(), exc
        )
        _cache[user_id] = (None, time.monotonic() + CACHE_TTL_SECONDS)
        return None

    status = str(member.status)
    ok = status in _OK_STATUSES or (
        status == "restricted" and bool(getattr(member, "is_member", False))
    )
    _cache[user_id] = (ok, time.monotonic() + CACHE_TTL_SECONDS)
    return ok


async def bot_is_admin(bot: Bot) -> Optional[bool]:
    """Health check: is the bot an admin of the required channel?"""
    try:
        member = await bot.get_chat_member(chat_id=channel_ref(), user_id=bot.id)
    except TelegramAPIError as exc:
        log.warning("Bot admin check failed for %s: %s", channel_ref(), exc)
        return None
    return str(member.status) in {"creator", "administrator"}
