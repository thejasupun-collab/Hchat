"""Middlewares: one DB session per update, access control and UI language."""

from __future__ import annotations

import contextlib
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import (
    CallbackQuery,
    Message,
    PreCheckoutQuery,
    TelegramObject,
    User,
)
from sqlalchemy import select

from config import is_admin
from database import Database
from keyboards import join_gate_keyboard
from models import User as UserModel, utcnow
from services import membership
from services.i18n import normalize, t
from services.settings import runtime

log = logging.getLogger(__name__)


class DatabaseMiddleware(BaseMiddleware):
    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self.db.session() as session:
            data["session"] = session
            data["db"] = self.db
            data.setdefault("lang", runtime.get_str("default_ui_language"))
            try:
                return await handler(event, data)
            except Exception:
                await session.rollback()
                raise


class AccessMiddleware(BaseMiddleware):
    """Tracks presence counters, resolves the UI language, blocks banned users."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session = data.get("session")
        user: User | None = data.get("event_from_user") or getattr(
            event, "from_user", None
        )
        if session is None or user is None or user.is_bot:
            return await handler(event, data)

        admin = is_admin(user.id)
        stmt = select(UserModel).where(UserModel.telegram_id == user.id)
        row = (await session.execute(stmt)).scalar_one_or_none()

        if row is not None:
            row.last_seen_at = utcnow()
            row.username = user.username
            row.full_name = user.full_name
            if isinstance(event, Message):
                row.messages += 1
            await session.commit()

        # UI language: stored choice -> Telegram locale -> panel default.
        lang = normalize(
            row.ui_language
            if row is not None
            else (user.language_code or runtime.get_str("default_ui_language"))
        )
        data["lang"] = lang
        data["is_admin"] = admin
        data["user_row"] = row

        if row is not None and row.is_banned and not admin:
            log.info("Blocked banned user %s", user.id)
            await _reject(event, t(lang, "security.banned"), t(lang, "security.blocked_alert"))
            return None

        if runtime.get_bool("maintenance_mode") and not admin:
            await _reject(
                event, t(lang, "security.maintenance"), t(lang, "security.maintenance")
            )
            return None

        return await handler(event, data)


async def _reject(event: TelegramObject, text: str, alert: str) -> None:
    if isinstance(event, Message):
        await event.answer(text)
    elif isinstance(event, CallbackQuery):
        await event.answer(alert, show_alert=True)


class MembershipMiddleware(BaseMiddleware):
    """Forces every user to join the configured channel before using the bot.

    Admins, payment updates and the “✅ I joined” button itself always pass.
    If the check cannot be performed (bot not an admin, bad username) the gate
    fails open and the problem is shown under /admin → 💚 Health.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        bot = data.get("bot")
        user: User | None = data.get("event_from_user") or getattr(
            event, "from_user", None
        )
        if bot is None or user is None or user.is_bot:
            return await handler(event, data)

        if is_admin(user.id) or not membership.enabled():
            return await handler(event, data)

        # Never block the gate button or a payment that is already in flight.
        if isinstance(event, CallbackQuery) and (event.data or "") == "gate:check":
            return await handler(event, data)
        if isinstance(event, PreCheckoutQuery):
            return await handler(event, data)
        if isinstance(event, Message) and event.successful_payment is not None:
            return await handler(event, data)

        ok = await membership.is_member(bot, user.id)
        if ok is False:
            await _send_join_prompt(event, data.get("lang") or "en")
            return None
        return await handler(event, data)


async def _send_join_prompt(event: TelegramObject, lang: str) -> None:
    text = t(lang, "gate.text", channel=membership.channel_ref())
    markup = join_gate_keyboard(lang, membership.channel_url())

    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup)
    elif isinstance(event, CallbackQuery):
        await event.answer(t(lang, "gate.not_yet"), show_alert=True)
        with contextlib.suppress(Exception):
            await event.message.answer(text, reply_markup=markup)
