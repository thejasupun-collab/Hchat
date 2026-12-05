"""Girls' Earn section: match language, online/offline, earnings.

Only girls see this entry (``girl:earn``); everyone else is a normal user.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select

from database import Database
from handlers.start import get_or_create_user
from keyboards import LANGUAGES, cancel_keyboard, earn_menu, girl_language_keyboard
from models import (
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_OFFLINE,
    HostEarning,
    utcnow,
)
from services import matching, sessions
from services.i18n import language_name, t
from services.settings import runtime

log = logging.getLogger(__name__)
router = Router(name="girl")

# Track which girls are in "set price" mode.
_setting_price: set[int] = set()


class _PriceInputFilter(BaseFilter):
    """Match only while the sender is actively setting a price.

    A bare ``F.text`` catch-all would shadow every later text handler
    (the adult DOB gate, redeem codes, report reasons, …), which broke the
    18+ flow. This filter keeps the price input scoped to price mode only.
    """

    async def __call__(self, message: Message) -> bool:
        return message.from_user is not None and message.from_user.id in _setting_price


async def _earned(session, user_id: int, status: str) -> int:
    stmt = select(func.coalesce(func.sum(HostEarning.amount), 0)).where(
        HostEarning.host_id == user_id, HostEarning.status == status
    )
    return int(await session.scalar(stmt) or 0)


async def _send_panel(
    message, session, user, lang: str, *, notice: str | None = None
) -> None:
    pending = await _earned(session, user.id, "pending")
    text = notice or t(
        lang,
        "earn.panel",
        status=t(lang, "start.status_online")
        if user.is_online
        else t(lang, "start.status_offline"),
        language=language_name(user.language),
        pending=pending,
        total=user.total_earnings,
        percent=runtime.get_int("host_earning_percent"),
    )
    await message.answer(text, reply_markup=earn_menu(lang, user.is_online, user.price_stars))


@router.callback_query(F.data == "girl:earn")
async def cb_earn(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    await callback.answer()
    if user.language_set_at is None:
        # First visit: a match language is mandatory before going online.
        await callback.message.answer(
            t(lang, "earn.lang_prompt"),
            reply_markup=girl_language_keyboard(user.language),
        )
        return
    await _send_panel(callback.message, session, user, lang)


@router.callback_query(F.data == "girl:lang")
async def cb_language_menu(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(
        t(lang, "earn.lang_prompt"),
        reply_markup=girl_language_keyboard(
            user.language if user.language_set_at else ""
        ),
    )


@router.callback_query(F.data.startswith("girl:lang:"))
async def cb_set_language(callback: CallbackQuery, session, lang: str) -> None:
    code = (callback.data or "").split(":")[-1]
    if code not in LANGUAGES:
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return

    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    user.language = code
    user.language_set_at = utcnow()
    await session.commit()

    saved = t(lang, "earn.lang_saved", name=language_name(code))
    await callback.answer(saved)
    await _send_panel(callback.message, session, user, lang, notice=saved)


@router.callback_query(F.data == "girl:online")
async def cb_online(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return
    if user.language_set_at is None:
        await callback.answer(t(lang, "earn.need_language"), show_alert=True)
        await callback.message.answer(
            t(lang, "earn.lang_prompt"), reply_markup=girl_language_keyboard("")
        )
        return

    user.is_online = True
    user.status = STATUS_AVAILABLE
    user.last_seen_at = utcnow()
    await session.commit()

    await callback.answer("🟢")
    await callback.message.answer(
        t(lang, "girl.online_saved"), reply_markup=earn_menu(lang, True)
    )


@router.callback_query(F.data == "girl:offline")
async def cb_offline(
    callback: CallbackQuery, session, db: Database, lang: str
) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    active = await matching.get_active_chat(session, user.id)
    user.is_online = False
    user.status = STATUS_OFFLINE
    await session.commit()

    if active is not None:
        chat = await sessions.end_chat(db, active.id, "host_offline")
        if chat is not None:
            await sessions.announce_end(callback.bot, db, chat, reason="host_offline")

    await callback.answer("🔴")
    await callback.message.answer(
        t(lang, "girl.offline_saved"), reply_markup=earn_menu(lang, False)
    )


@router.callback_query(F.data == "me:earnings")
async def cb_earnings(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    pending = await _earned(session, user.id, "pending")
    paid = await _earned(session, user.id, "paid")
    await callback.answer()
    await callback.message.answer(
        t(
            lang,
            "earnings.text",
            pending=pending,
            paid=paid,
            total=user.total_earnings,
            trust=user.trust_score,
            minimum=runtime.get_int("payout_minimum"),
            percent=runtime.get_int("host_earning_percent"),
        ),
        reply_markup=earn_menu(lang, user.is_online),
    )


@router.message(Command("earn"))
async def cmd_earn(message: Message, session, lang: str) -> None:
    user = await get_or_create_user(session, message.from_user)
    if user.role != ROLE_GIRL:
        await message.answer(t(lang, "earn.only_girls"))
        return
    if user.language_set_at is None:
        await message.answer(
            t(lang, "earn.lang_prompt"),
            reply_markup=girl_language_keyboard(user.language),
        )
        return
    await _send_panel(message, session, user, lang)


# --------------------------------------------------------------- set price
@router.callback_query(F.data == "girl:setprice")
async def cb_set_price(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return
    _setting_price.add(callback.from_user.id)
    await callback.answer()
    await callback.message.answer(
        t(lang, "earn.price_prompt", current=user.price_stars or runtime.get_int("adult_price_stars")),
        reply_markup=cancel_keyboard(lang),
    )


@router.message(_PriceInputFilter(), F.text)
async def handle_price_input(message: Message, session, lang: str) -> None:
    """Catch price input: a girl sent a number after tapping 'Set Price'."""
    text = (message.text or "").strip()
    if not text.isdigit():
        return
    _setting_price.discard(message.from_user.id)
    user = await get_or_create_user(session, message.from_user)
    if user.role != ROLE_GIRL:
        return
    stars = int(text)
    if stars < 10 or stars > 10000:
        await message.answer(t(lang, "earn.price_bad"))
        return
    user.price_stars = stars
    await session.commit()
    await message.answer(t(lang, "earn.price_saved", price=stars))
    await _send_panel(message, session, user, lang)


@router.callback_query(F.data == "girl:noop")
async def cb_girl_noop(callback: CallbackQuery) -> None:
    await callback.answer()


# --------------------------------------------------------------- stay online
@router.callback_query(F.data == "stay:online")
async def cb_stay_online(
    callback: CallbackQuery, session, db: Database, lang: str
) -> None:
    """Girl clicked 'Stay Online' after a chat ended."""
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    user.is_online = True
    user.status = STATUS_AVAILABLE
    user.idle_check_at = None
    user.last_seen_at = utcnow()
    await session.commit()

    await callback.answer("🔵")
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        t(lang, "session.stay_online_saved"), reply_markup=earn_menu(lang, True)
    )


@router.callback_query(F.data == "stay:offline")
async def cb_go_offline(
    callback: CallbackQuery, session, lang: str
) -> None:
    """Girl clicked 'Go Offline' after a chat ended."""
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    user.is_online = False
    user.status = STATUS_OFFLINE
    user.idle_check_at = None
    await session.commit()

    await callback.answer("🔴")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        t(lang, "session.idle_offline"), reply_markup=earn_menu(lang, False)
    )


# --------------------------------------------------------------- idle check
@router.callback_query(F.data == "idle:yes")
async def cb_idle_yes(
    callback: CallbackQuery, session, lang: str
) -> None:
    """Girl responded 'Yes, I'm here' to the idle check."""
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    user.idle_check_at = None
    user.last_seen_at = utcnow()
    await session.commit()

    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        t(lang, "session.idle_online_kept"), reply_markup=earn_menu(lang, True)
    )


@router.callback_query(F.data == "idle:no")
async def cb_idle_no(
    callback: CallbackQuery, session, lang: str
) -> None:
    """Girl responded 'No, go offline' to the idle check."""
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    user.is_online = False
    user.status = STATUS_OFFLINE
    user.idle_check_at = None
    await session.commit()

    await callback.answer("🔴")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        t(lang, "session.idle_offline"), reply_markup=earn_menu(lang, False)
    )
