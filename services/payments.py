"""Telegram Stars payments, automatic refunds and the credits fallback."""

from __future__ import annotations

import logging
import uuid
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import Database
from keyboards import credit_choice_keyboard
from models import (
    PAYMENT_CONSUMED,
    PAYMENT_CREDITED,
    PAYMENT_PAID,
    PAYMENT_REFUND_PENDING,
    PAYMENT_REFUNDED,
    Payment,
    User,
    utcnow,
)
from services.i18n import t
from services.notify import notify, notify_admins
from services.settings import runtime

log = logging.getLogger(__name__)

PAYLOAD_PREFIX = "adult"


# ------------------------------------------------------------------ payloads
def build_payload(price: int, language: str = "en", host_hint: int = 0) -> str:
    """``adult:<price>:<lang>:<host_hint>:<nonce>`` — price and language locked."""
    lang = (language or "en").lower()[:8]
    return f"{PAYLOAD_PREFIX}:{price}:{lang}:{host_hint}:{uuid.uuid4().hex[:10]}"


def parse_payload(payload: str) -> Optional[tuple[int, str, int]]:
    """Return ``(price, language, host_hint)``.

    Also understands the legacy 4-part ``adult:<price>:<host>:<nonce>`` form so
    invoices created before this change still validate.
    """
    parts = (payload or "").split(":")
    if not parts or parts[0] != PAYLOAD_PREFIX:
        return None
    try:
        if len(parts) == 5:
            return int(parts[1]), (parts[2] or "en"), int(parts[3])
        if len(parts) == 4:  # legacy: adult:<price>:<host_hint>:<nonce>
            return int(parts[1]), "en", int(parts[2])
    except ValueError:
        return None
    return None


# ----------------------------------------------------------------- recording
async def record_payment(
    session: AsyncSession,
    *,
    user_db_id: int,
    payload: str,
    charge_id: Optional[str],
    stars: int,
    status: str = PAYMENT_PAID,
    note: Optional[str] = None,
) -> Payment:
    payment = Payment(
        user_id=user_db_id,
        payload=payload,
        charge_id=charge_id,
        stars=stars,
        status=status,
        note=note,
    )
    session.add(payment)
    await session.commit()
    await session.refresh(payment)
    log.info("Payment #%s recorded (%s stars, %s)", payment.id, stars, status)
    return payment


async def set_status(
    session: AsyncSession,
    payment_id: int,
    status: str,
    note: Optional[str] = None,
    chat_id: Optional[int] = None,
) -> Optional[Payment]:
    payment = await session.get(Payment, payment_id)
    if payment is None:
        return None
    payment.status = status
    if note is not None:
        payment.note = note[:250]
    if chat_id is not None:
        payment.chat_id = chat_id
    if status in {PAYMENT_REFUNDED, PAYMENT_CREDITED, PAYMENT_CONSUMED}:
        payment.resolved_at = utcnow()
    await session.commit()
    return payment


# -------------------------------------------------------------------- refunds
async def refund_stars(bot: Bot, telegram_id: int, charge_id: str) -> tuple[bool, str]:
    try:
        await bot.refund_star_payment(
            user_id=telegram_id, telegram_payment_charge_id=charge_id
        )
        return True, ""
    except TelegramAPIError as exc:
        log.warning("Refund failed for %s: %s", telegram_id, exc)
        return False, str(exc)


async def price_in_stars() -> int:
    return runtime.get_int("adult_price_stars")


async def has_open_payment(session: AsyncSession, user_db_id: int) -> bool:
    """True when a paid-but-unsettled payment exists (search still running)."""
    stmt = (
        select(Payment.id)
        .where(Payment.user_id == user_db_id, Payment.status == PAYMENT_PAID)
        .limit(1)
    )
    return (await session.execute(stmt)).scalars().first() is not None


async def settle_unmatched(bot: Bot, db: Database, payment_id: int) -> str:
    """No girl accepted: give the value back to the user.

    With ``auto_credit_on_no_match`` on (default) the full amount lands in the
    profile balance (``users.credits``) — Stars payments included — and the
    payment is marked ``credited``. Turning the setting off restores the old
    refund-first behaviour.

    Returns ``refunded`` / ``refund_pending`` / ``credited`` / ``missing``.
    """
    status = PAYMENT_REFUND_PENDING
    telegram_id: Optional[int] = None
    stars = 0
    balance = 0
    credited = False
    lang = "en"

    async with db.session() as session:
        payment = await session.get(Payment, payment_id)
        if payment is None:
            return "missing"
        if payment.status in {PAYMENT_REFUNDED, PAYMENT_CREDITED}:
            return payment.status
        user = await session.get(User, payment.user_id)
        if user is None:
            return "missing"

        telegram_id = user.telegram_id
        stars = payment.stars
        charge_id = payment.charge_id
        lang = user.ui_language or "en"
        auto_credit = runtime.get_bool("auto_credit_on_no_match")

        if auto_credit or not charge_id:
            # Credits-paid sessions are always returned to the balance; with the
            # setting on, Stars payments are converted to balance credits too.
            user.credits += payment.stars
            balance = user.credits
            credited = True
            new_status = PAYMENT_CREDITED if auto_credit else PAYMENT_REFUNDED
            note = "no match — auto credit" if auto_credit else "credits returned"
            await set_status(session, payment_id, new_status, note)
            status = new_status
        else:
            ok, error = await refund_stars(bot, telegram_id, charge_id)
            if ok:
                await set_status(session, payment_id, PAYMENT_REFUNDED, "auto refund")
                status = PAYMENT_REFUNDED
            else:
                await set_status(
                    session, payment_id, PAYMENT_REFUND_PENDING, f"refund failed: {error}"
                )

    if telegram_id is None:
        return status

    if credited:
        await notify(
            bot,
            telegram_id,
            t(lang, "pay.auto_credited", stars=stars, balance=balance),
        )
    elif status == PAYMENT_REFUNDED:
        await notify(bot, telegram_id, t(lang, "pay.refunded", stars=stars))
    else:
        await notify(
            bot,
            telegram_id,
            t(lang, "pay.refund_failed"),
            reply_markup=credit_choice_keyboard(payment_id, lang),
        )
        await notify_admins(
            bot,
            "⚠️ <b>Refund pending</b>\n"
            f"User: <code>{telegram_id}</code>\nPayment: #{payment_id} · {stars}⭐",
        )
    return status


async def retry_refund(bot: Bot, db: Database, payment_id: int) -> str:
    async with db.session() as session:
        payment = await session.get(Payment, payment_id)
        if payment is None or payment.status in {PAYMENT_REFUNDED, PAYMENT_CREDITED}:
            return "done"
        user = await session.get(User, payment.user_id)
        if user is None or not payment.charge_id:
            return "failed"
        telegram_id, charge_id = user.telegram_id, payment.charge_id
        stars = payment.stars
        lang = user.ui_language or "en"

    ok, error = await refund_stars(bot, telegram_id, charge_id)
    if ok:
        async with db.session() as session:
            await set_status(session, payment_id, PAYMENT_REFUNDED, "manual refund")
        await notify(bot, telegram_id, t(lang, "pay.retry_ok", stars=stars))
        return PAYMENT_REFUNDED

    async with db.session() as session:
        await set_status(session, payment_id, PAYMENT_REFUND_PENDING, error)
    return "failed"


async def convert_to_credit(db: Database, payment_id: int) -> str:
    """Only ever called after an explicit click on "Keep as credit"."""
    async with db.session() as session:
        payment = await session.get(Payment, payment_id)
        if payment is None:
            return "missing"
        if payment.status in {PAYMENT_REFUNDED, PAYMENT_CREDITED}:
            return "done"
        user = await session.get(User, payment.user_id)
        if user is None:
            return "missing"
        user.credits += payment.stars
        await set_status(session, payment_id, PAYMENT_CREDITED, "kept as credit")
        stars = payment.stars
    log.info("Payment #%s converted to %s credits", payment_id, stars)
    return PAYMENT_CREDITED

