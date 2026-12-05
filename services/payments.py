"""Telegram Stars payments, automatic refunds and the credits fallback."""

from __future__ import annotations

import logging
import uuid
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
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
def build_payload(price: int, host_hint: int = 0) -> str:
    """``adult:<price>:<host_hint>:<nonce>`` — the price is locked inside."""
    return f"{PAYLOAD_PREFIX}:{price}:{host_hint}:{uuid.uuid4().hex[:10]}"


def parse_payload(payload: str) -> Optional[tuple[int, int]]:
    parts = (payload or "").split(":")
    if len(parts) != 4 or parts[0] != PAYLOAD_PREFIX:
        return None
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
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
) -> Payment:
    payment = Payment(
        user_id=user_db_id,
        payload=payload,
        charge_id=charge_id,
        stars=stars,
        status=status,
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


async def settle_unmatched(bot: Bot, db: Database, payment_id: int) -> str:
    """No host could take the session: refund, else let the user choose.

    Returns ``refunded`` / ``refund_pending`` / ``credited`` / ``missing``.
    """
    status = PAYMENT_REFUND_PENDING
    telegram_id: Optional[int] = None
    stars = 0
    used_credits = False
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

        telegram_id, stars, charge_id = user.telegram_id, payment.stars, payment.charge_id
        lang = user.ui_language or "en"

        if charge_id:
            ok, error = await refund_stars(bot, telegram_id, charge_id)
            if ok:
                await set_status(session, payment_id, PAYMENT_REFUNDED, "auto refund")
                status = PAYMENT_REFUNDED
            else:
                await set_status(
                    session, payment_id, PAYMENT_REFUND_PENDING, f"refund failed: {error}"
                )
        else:
            # Paid from the in-bot credit balance: always refundable.
            used_credits = True
            user.credits += payment.stars
            await set_status(session, payment_id, PAYMENT_REFUNDED, "credits returned")
            status = PAYMENT_REFUNDED

    if telegram_id is None:
        return status

    if status == PAYMENT_REFUNDED:
        if used_credits:
            text = t(lang, "pay.credits_returned", stars=stars)
        else:
            text = t(lang, "pay.refunded", stars=stars)
        await notify(bot, telegram_id, text)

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

