"""18+ flow: age gate → language → payment → host matching → session."""

from __future__ import annotations

import logging
from datetime import date, datetime

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery

from database import Database
from keyboards import LANGUAGES, cancel_keyboard, language_keyboard
from models import (
    PAYMENT_PAID,
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_IN_CHAT,
    User,
    utcnow,
)
from services import adult_flow, matching, payments
from services.i18n import t
from services.notify import notify_admins
from services.offers import offers
from services.settings import runtime
from services.tasks import spawn
from states import AdultFlow, AgeGate

log = logging.getLogger(__name__)
router = Router(name="adult")


def _parse_dob(text: str) -> date | None:
    cleaned = (text or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
        if 1900 <= parsed.year <= date.today().year:
            return parsed
    return None


def _age(dob: date) -> int:
    today = date.today()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


async def _ask_language(message: Message, state: FSMContext, lang: str) -> None:
    await state.set_state(AdultFlow.waiting_language)
    await message.answer(
        t(
            lang,
            "adult.language_prompt",
            price=runtime.get_int("adult_price_stars"),
            minutes=runtime.get_int("session_minutes"),
        ),
        reply_markup=language_keyboard(),
    )


@router.callback_query(F.data == "chat:adult")
async def cb_adult_chat(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    user = await get_or_create_user(session, callback.from_user)

    if user.role == ROLE_GIRL:
        await callback.answer(t(lang, "adult.only_hosts_section"), show_alert=True)
        return

    if await matching.get_active_chat(session, user.id) is not None:
        await callback.answer(t(lang, "adult.already_in_chat"), show_alert=True)
        return

    await callback.answer()

    if not user.is_adult_verified:
        await state.set_state(AgeGate.waiting_dob)
        await callback.message.answer(
            t(lang, "adult.dob_prompt"), reply_markup=cancel_keyboard(lang)
        )
        return

    await _ask_language(callback.message, state, lang)


@router.message(AgeGate.waiting_dob, F.text)
async def handle_dob(message: Message, session, state: FSMContext, lang: str) -> None:
    from handlers.start import get_or_create_user

    dob = _parse_dob(message.text or "")
    if dob is None:
        await message.answer(t(lang, "adult.dob_bad"))
        return

    age = _age(dob)
    user = await get_or_create_user(session, message.from_user)

    if age < 18:
        user.is_banned = True
        user.ban_reason = "underage (self-declared DOB)"
        await session.commit()
        await state.clear()
        await message.answer(t(lang, "adult.underage"))
        await notify_admins(
            message.bot,
            "🚫 <b>Underage block</b>\n"
            f"User: <code>{user.telegram_id}</code>\nDOB: {dob.strftime('%d/%m/%Y')}",
        )
        return

    user.birth_year = dob.year
    user.age_confirmed_at = utcnow()
    await session.commit()

    await state.clear()
    await message.answer(t(lang, "adult.verified", age=age))
    await _ask_language(message, state, lang)


async def _charge_or_invoice(
    bot: Bot,
    message: Message,
    session,
    db: Database,
    user: User,
    price: int,
    language: str,
    lang: str,
    preferred_host: int = 0,
) -> None:
    """Pay from credits when possible, otherwise send a Stars invoice."""
    if user.credits >= price:
        user.credits -= price
        await session.commit()
        payment = await payments.record_payment(
            session,
            user_db_id=user.id,
            payload=payments.build_payload(price, preferred_host),
            charge_id=None,
            stars=price,
            status=PAYMENT_PAID,
        )
        await message.answer(
            t(lang, "adult.paid_credits", price=price, language=language.upper())
        )
        spawn(
            adult_flow.run_host_search(
                bot,
                db,
                guy_telegram_id=user.telegram_id,
                language=language,
                payment_id=payment.id,
                preferred_host_telegram_id=preferred_host or None,
            ),
            name=f"search-{user.telegram_id}",
        )
        return

    await message.answer_invoice(
        title=t(lang, "adult.invoice_title"),
        description=t(
            lang,
            "adult.invoice_desc",
            minutes=runtime.get_int("session_minutes"),
            language=language.upper(),
        ),
        payload=payments.build_payload(price, preferred_host),
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=t(lang, "adult.invoice_title"), amount=price)],
    )


@router.callback_query(AdultFlow.waiting_language, F.data.startswith("lang:"))
async def cb_language(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    code = (callback.data or "").split(":", 1)[-1]
    if code not in LANGUAGES:
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return

    user = await get_or_create_user(session, callback.from_user)
    user.language = code
    await session.commit()
    await state.clear()

    price = runtime.get_int("adult_price_stars")
    if await matching.online_host_count(session, code) == 0:
        await callback.answer()
        await callback.message.answer(
            t(lang, "adult.no_hosts", language=LANGUAGES[code])
        )
        return

    await callback.answer()
    await _charge_or_invoice(
        callback.bot, callback.message, session, db, user, price, code, lang
    )


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery) -> None:
    parsed = payments.parse_payload(query.invoice_payload)
    if parsed is None or parsed[0] != query.total_amount:
        await query.answer(ok=False, error_message=t("en", "adult.price_changed"))
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(
    message: Message, session, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    info = message.successful_payment
    if info is None:
        return

    user = await get_or_create_user(session, message.from_user)
    parsed = payments.parse_payload(info.invoice_payload)
    host_hint = parsed[1] if parsed is not None else 0

    payment = await payments.record_payment(
        session,
        user_db_id=user.id,
        payload=info.invoice_payload,
        charge_id=info.telegram_payment_charge_id,
        stars=info.total_amount,
        status=PAYMENT_PAID,
    )

    await message.answer(
        t(
            lang,
            "adult.payment_received",
            stars=info.total_amount,
            language=(user.language or "en").upper(),
        )
    )
    spawn(
        adult_flow.run_host_search(
            message.bot,
            db,
            guy_telegram_id=user.telegram_id,
            language=user.language or "en",
            payment_id=payment.id,
            preferred_host_telegram_id=host_hint or None,
        ),
        name=f"search-{user.telegram_id}",
    )


# --------------------------------------------------------------- host offers
@router.callback_query(F.data.startswith("offer:"))
async def cb_offer(callback: CallbackQuery, session, lang: str) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return

    _, action, token = parts
    offer = offers.get(token)
    if offer is None:
        await callback.answer(t(lang, "adult.offer_expired"), show_alert=True)
        return
    if callback.from_user.id != offer.host_telegram_id:
        await callback.answer(t(lang, "adult.offer_not_yours"), show_alert=True)
        return

    accepted = action == "accept"
    if not offer.decide(accepted):
        await callback.answer(t(lang, "adult.already_decided"))
        return

    host = await matching.get_user(session, callback.from_user.id)
    if accepted and host is not None:
        host.status = STATUS_IN_CHAT
        await session.commit()

    await callback.answer(
        t(lang, "adult.accepted") if accepted else t(lang, "adult.ignored")
    )
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # message may be too old to edit
        pass


# ------------------------------------------------------------- "chat again"
@router.callback_query(F.data.startswith("again:"))
async def cb_chat_again(
    callback: CallbackQuery, session, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    try:
        host_tg = int((callback.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return

    user = await get_or_create_user(session, callback.from_user)
    if await matching.get_active_chat(session, user.id) is not None:
        await callback.answer(t(lang, "adult.already_in_chat"), show_alert=True)
        return

    host = await matching.get_user(session, host_tg)
    if host is None or host.role != ROLE_GIRL or not host.is_online:
        await callback.answer(t(lang, "adult.host_offline"), show_alert=True)
        return
    if host.status != STATUS_AVAILABLE:
        await callback.answer(t(lang, "adult.host_busy"), show_alert=True)
        return

    await callback.answer()
    await _charge_or_invoice(
        callback.bot,
        callback.message,
        session,
        db,
        user,
        runtime.get_int("adult_price_stars"),
        host.language,
        lang,
        preferred_host=host_tg,
    )


# ------------------------------------------------------- refund / credit choice
async def _owns_payment(session, payment_id: int, telegram_id: int) -> bool:
    payment = await session.get(payments.Payment, payment_id)
    if payment is None:
        return False
    user = await session.get(User, payment.user_id)
    return user is not None and user.telegram_id == telegram_id


@router.callback_query(F.data.startswith("refund:retry:"))
async def cb_refund_retry(
    callback: CallbackQuery, session, db: Database, lang: str
) -> None:
    try:
        payment_id = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return
    if not await _owns_payment(session, payment_id, callback.from_user.id):
        await callback.answer(t(lang, "pay.not_yours"), show_alert=True)
        return

    result = await payments.retry_refund(callback.bot, db, payment_id)
    if result == payments.PAYMENT_REFUNDED:
        await callback.answer(t(lang, "pay.retry_ok", stars="✔"))
    else:
        await callback.answer(t(lang, "pay.refund_failed"), show_alert=True)


@router.callback_query(F.data.startswith("refund:credit:"))
async def cb_refund_credit(
    callback: CallbackQuery, session, db: Database, lang: str
) -> None:
    try:
        payment_id = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return
    if not await _owns_payment(session, payment_id, callback.from_user.id):
        await callback.answer(t(lang, "pay.not_yours"), show_alert=True)
        return

    result = await payments.convert_to_credit(db, payment_id)
    if result == payments.PAYMENT_CREDITED:
        await callback.answer(t(lang, "pay.credit_keep"))
        await callback.message.answer(t(lang, "pay.credit_added"))
    else:
        await callback.answer(t(lang, "pay.already_settled"), show_alert=True)


