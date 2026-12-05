"""Girls' Earn section: match language, online/offline, earnings.

Only girls see this entry (``girl:earn``); everyone else is a normal user.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from html import escape

import config
from aiocryptopay import AioCryptoPay
from aiogram import F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select

from database import Database
from handlers.start import get_or_create_user
from keyboards import (
    LANGUAGES,
    cancel_keyboard,
    earn_menu,
    earnings_keyboard,
    girl_language_keyboard,
)
from models import (
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_OFFLINE,
    HostEarning,
    utcnow,
)
from services import matching, sessions
from services.i18n import language_name, t
from services.notify import notify_admins
from services.settings import runtime

log = logging.getLogger(__name__)
router = Router(name="girl")

# Track which girls are in "set price" mode.
_setting_price: set[int] = set()
# Guard against a double-tap starting two payouts for the same girl.
_redeeming: set[int] = set()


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


def _as_aware(value):
    """SQLite returns naive datetimes; make them safe to compare with now()."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _usdt_amount(credits: int) -> float:
    """Credits -> USDT (100 credits == 1 USDT by default)."""
    return round(credits / max(1, config.CREDITS_PER_USDT), 2)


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
    """Girl's earnings dashboard with the 10-day payout countdown."""
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return

    await callback.answer()
    credits = user.total_credits
    usdt = _usdt_amount(credits)
    base = _as_aware(user.last_payout_date or user.first_earn_date)

    lines = [
        t(lang, "earnings.header"),
        "",
        t(lang, "earnings.credits", credits=credits),
        t(lang, "earnings.usdt", usdt=usdt),
        "",
    ]

    if base is None:
        lines.append(t(lang, "earnings.start"))
        state = "none"
    elif credits <= 0:
        lines.append(t(lang, "earnings.zero"))
        state = "none"
    else:
        next_payout = base + timedelta(days=config.PAYOUT_COOLDOWN_DAYS)
        now = datetime.now(timezone.utc)
        if now < next_payout:
            delta = next_payout - now
            lines.append(
                t(lang, "earnings.next", days=delta.days, hours=delta.seconds // 3600)
            )
            state = "locked"
        else:
            lines.append(t(lang, "earnings.ready"))
            state = "ready"

    await callback.message.answer(
        "\n".join(lines), reply_markup=earnings_keyboard(lang, state=state)
    )


@router.callback_query(F.data == "redeem_locked")
async def cb_redeem_locked(callback: CallbackQuery, lang: str) -> None:
    await callback.answer(t(lang, "earnings.alerts.locked"), show_alert=True)


@router.callback_query(F.data == "redeem_now")
async def cb_redeem_now(callback: CallbackQuery, session, lang: str) -> None:
    """Send the girl's whole credit balance to her CryptoBot wallet.

    Credits are only deducted after the CryptoBot transfer succeeds; any error
    leaves the balance untouched so nothing is ever lost.
    """
    user = await get_or_create_user(session, callback.from_user)
    if user.role != ROLE_GIRL:
        await callback.answer(t(lang, "earn.only_girls"), show_alert=True)
        return
    if user.telegram_id in _redeeming:
        await callback.answer(t(lang, "earnings.alerts.busy"), show_alert=True)
        return

    base = _as_aware(user.last_payout_date or user.first_earn_date)
    now = datetime.now(timezone.utc)
    if base is None or user.total_credits <= 0:
        await callback.answer(t(lang, "earnings.alerts.none"), show_alert=True)
        return
    if now < base + timedelta(days=config.PAYOUT_COOLDOWN_DAYS):
        await callback.answer(t(lang, "earnings.alerts.locked"), show_alert=True)
        return

    _redeeming.add(user.telegram_id)
    try:
        credits = user.total_credits
        usdt_amount = _usdt_amount(credits)
        # A stable per-cycle spend_id makes the transfer idempotent: retrying
        # after a timeout can never pay twice (CryptoBot dedupes on spend_id).
        spend_id = f"payout_{user.id}_{int(base.timestamp())}"
        try:
            token = (config.CRYPTO_PAY_TOKEN or "").strip()
            if not token:
                raise RuntimeError("CRYPTO_PAY_TOKEN is not configured")
            async with AioCryptoPay(token=token) as client:
                await client.transfer(
                    user_id=user.telegram_id,
                    asset="USDT",
                    amount=usdt_amount,
                    spend_id=spend_id,
                    comment="Chat earnings",
                )
        except Exception:  # noqa: BLE001 - never deduct on a failed payout
            log.exception("Crypto payout failed for %s", user.telegram_id)
            try:
                await callback.message.edit_text(t(lang, "earnings.failed"))
            except Exception:  # message may be too old to edit
                await callback.message.answer(t(lang, "earnings.failed"))
            await callback.answer()
            return

        # Success: deduct, start the next cooldown and settle the legacy ledger
        # so an admin payout can never pay the same credits twice.
        paid_at = datetime.now(timezone.utc)
        user.total_credits = 0
        user.last_payout_date = paid_at
        pending = list(
            (
                await session.execute(
                    select(HostEarning).where(
                        HostEarning.host_id == user.id, HostEarning.status == "pending"
                    )
                )
            )
            .scalars()
            .all()
        )
        for entry in pending:
            entry.status = "paid"
            entry.paid_at = paid_at
        await session.commit()

        who = escape(
            f"@{user.username}"
            if user.username
            else (user.full_name or str(user.telegram_id))
        )
        try:
            await callback.message.edit_text(
                t(lang, "earnings.redeemed", usdt=usdt_amount),
                reply_markup=earnings_keyboard(lang, state="none"),
            )
        except Exception:  # message may be too old to edit
            await callback.message.answer(
                t(lang, "earnings.redeemed", usdt=usdt_amount),
                reply_markup=earnings_keyboard(lang, state="none"),
            )
        await callback.answer()
        await notify_admins(
            callback.bot, t(lang, "earnings.admin", who=who, usdt=usdt_amount)
        )
    finally:
        _redeeming.discard(user.telegram_id)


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
