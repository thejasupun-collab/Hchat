"""18+ flow: age gate → language → payment → host matching → session."""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from datetime import date, datetime

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery
from sqlalchemy import select

from database import Database
from keyboards import (
    LANGUAGES,
    accept_keyboard,
    adult_entry_keyboard,
    adult_pay_keyboard,
    cancel_keyboard,
    language_keyboard,
    tip_amount_keyboard,
    tip_keyboard,
)
from models import (
    CHAT_ADULT,
    PAYMENT_CONSUMED,
    PAYMENT_CREDITED,
    PAYMENT_PAID,
    PAYMENT_REFUNDED,
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_OFFLINE,
    STATUS_WAITING_ACCEPT,
    Payment,
    Tip,
    User,
    utcnow,
)
from services import matching, payments, sessions, stats
from services.i18n import t
from services.notify import notify
from services.notify import notify_admins
from services.offers import offers
from services.settings import runtime
from services.tasks import spawn
from states import AdultFlow, AgeGate

log = logging.getLogger(__name__)
router = Router(name="adult")

# Guys with a search currently in flight — the in-memory "payment in progress"
# lock. It is only ever a fast guard; the real safety net is the refund that
# every failure path in ``_run_single_search`` performs.
_active_searches: set[int] = set()
# Fallback timeout when the admin setting is missing/zero.
SEARCH_TIMEOUT_SECONDS = 60


async def _clear_lock(session, state: FSMContext, user: User) -> None:
    """Clear a stale 'payment in progress' lock so the guy can start again.

    Drops the FSM state and refunds any leftover ``PAID`` payment that no live
    search owns. A genuinely in-flight search (``_active_searches``) is left
    untouched so we never refund a search that is about to succeed.
    """
    await state.clear()
    if user.telegram_id in _active_searches:
        return
    stuck = list(
        (
            await session.execute(
                select(Payment).where(
                    Payment.user_id == user.id, Payment.status == PAYMENT_PAID
                )
            )
        )
        .scalars()
        .all()
    )
    if not stuck:
        return
    for payment in stuck:
        user.credits += payment.stars
        payment.status = PAYMENT_CREDITED
        payment.note = "stale lock cleared"[:250]
        payment.resolved_at = utcnow()
    await session.commit()
    log.info("Cleared %d stale payment lock(s) for %s", len(stuck), user.telegram_id)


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


async def _ask_language(
    message: Message, state: FSMContext, snapshot: dict, lang: str
) -> None:
    await state.set_state(AdultFlow.waiting_language)
    await message.answer(
        t(
            lang,
            "adult.language_prompt",
            price=runtime.get_int("adult_price_stars"),
            minutes=runtime.get_int("session_minutes"),
            online=snapshot.get("online", 0),
            in_chat=snapshot.get("in_chat", 0),
        ),
        reply_markup=language_keyboard(snapshot.get("by_language")),
    )


@router.callback_query(F.data == "chat:adult")
async def cb_adult_chat(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    user = await get_or_create_user(session, callback.from_user)

    # Clear any stuck FSM state / stale payment lock first so he is never blocked.
    await _clear_lock(session, state, user)

    # Auto-close any existing active chat so user can start a new search.
    active = await matching.get_active_chat(session, user.id)
    if active is not None:
        await callback.answer(t(lang, "adult.already_in_chat"), show_alert=True)
        ended = await sessions.end_chat(db, active.id, "stop")
        if ended is not None:
            await sessions.announce_end(callback.bot, db, ended, reason="stop")

    await callback.answer()
    snapshot = await stats.entry_snapshot(session, user)
    await callback.message.answer(
        t(
            lang,
            "adult.entry",
            online=snapshot["online"],
            in_chat=snapshot["in_chat"],
            credits=snapshot["credits"],
            price=runtime.get_int("adult_price_stars"),
            minutes=runtime.get_int("session_minutes"),
        ),
        reply_markup=adult_entry_keyboard(lang),
    )


@router.callback_query(F.data == "adult:continue")
async def cb_adult_continue(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    user = await get_or_create_user(session, callback.from_user)

    # Clear any stuck FSM state / stale payment lock first so he is never blocked.
    await _clear_lock(session, state, user)

    active = await matching.get_active_chat(session, user.id)
    if active is not None:
        await callback.answer(t(lang, "adult.already_in_chat"), show_alert=True)
        ended = await sessions.end_chat(db, active.id, "stop")
        if ended is not None:
            await sessions.announce_end(callback.bot, db, ended, reason="stop")

    await callback.answer()

    if not user.is_adult_verified:
        await state.set_state(AgeGate.waiting_dob)
        await callback.message.answer(
            t(lang, "adult.dob_prompt"), reply_markup=cancel_keyboard(lang)
        )
        return

    snapshot = await stats.entry_snapshot(session, user)
    await _ask_language(callback.message, state, snapshot, lang)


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
    snapshot = await stats.entry_snapshot(session, user)
    await _ask_language(message, state, snapshot, lang)


async def _refund_guy_credits(
    bot: Bot,
    db: Database,
    *,
    guy_telegram_id: int,
    payment_id: int | None,
    amount: int,
    lang: str,
    key: str,
) -> None:
    """Give ``amount`` credits back to the guy, settle the payment and tell him.

    Idempotent: an already-settled payment is never paid out twice, so
    overlapping failure paths can never double-credit.
    """
    async with db.session() as session:
        guy = await matching.get_user(session, guy_telegram_id)
        if payment_id is not None:
            payment = await session.get(Payment, payment_id)
            if payment is not None and payment.status in {
                PAYMENT_CREDITED,
                PAYMENT_REFUNDED,
                PAYMENT_CONSUMED,
            }:
                log.info("Payment #%s already settled — refund skipped", payment_id)
                return
        if guy is not None:
            guy.credits += amount
            lang = guy.ui_language or lang
        if payment_id is not None:
            await payments.set_status(
                session, payment_id, PAYMENT_CREDITED, "refunded: no match"
            )
        await session.commit()
    await notify(bot, guy_telegram_id, t(lang, key, price=amount))


async def _release_girl(db: Database, girl_db_id: int) -> None:
    """Put a girl who was waiting for accept back into the pool."""
    async with db.session() as session:
        girl = await session.get(User, girl_db_id)
        if girl is not None and girl.status == STATUS_WAITING_ACCEPT:
            girl.status = STATUS_AVAILABLE if girl.is_online else STATUS_OFFLINE
            await session.commit()


async def _run_single_search(
    bot: Bot,
    db: Database,
    *,
    guy_telegram_id: int,
    language: str,
    payment_id: int | None,
    lang: str,
    price: int,
    preferred_host_telegram_id: int | None = None,
) -> None:
    """Offer ONE random available girl; refund on failure, timeout or ignore.

    This is the whole 18+ matching engine: pick a host -> send the Accept/Ignore
    message inside ``try/except`` -> on any failure credit the guy back and tell
    him, on success wait the accept window and start the chat.
    """
    _active_searches.add(guy_telegram_id)
    offer_obj = None
    girl_db_id: int | None = None
    timeout = runtime.get_int("accept_timeout_seconds") or SEARCH_TIMEOUT_SECONDS

    try:
        # 1. Pick ONE available girl (language ignored on purpose). Honour an
        #    explicit "chat again" host when she is still available.
        async with db.session() as session:
            girl = None
            if (
                preferred_host_telegram_id
                and preferred_host_telegram_id != guy_telegram_id
            ):
                candidate = await matching.get_user(session, preferred_host_telegram_id)
                if (
                    candidate is not None
                    and candidate.role == ROLE_GIRL
                    and not candidate.is_banned
                    and candidate.status == STATUS_AVAILABLE
                ):
                    girl = candidate
            if girl is None:
                girl = await matching.get_random_available_host(
                    session, {guy_telegram_id}
                )

        if girl is None:
            log.info("No girl available for %s (%s)", guy_telegram_id, language)
            await _refund_guy_credits(
                bot,
                db,
                guy_telegram_id=guy_telegram_id,
                payment_id=payment_id,
                amount=price,
                lang=lang,
                key="adult.error_refunded",
            )
            return

        # 2. Send the Accept/Ignore offer. Every send failure is caught here and
        #    refunded immediately — this is the fix for the "stuck" payment.
        girl_lang = girl.ui_language or "en"
        offer_obj = offers.create(
            guy_telegram_id, girl.telegram_id, language, search_id=secrets.token_hex(6)
        )
        try:
            msg = await bot.send_message(
                girl.telegram_id,
                t(
                    girl_lang,
                    "adult.offer_prompt",
                    language=language.upper(),
                    timeout=timeout,
                ),
                reply_markup=accept_keyboard(offer_obj.token, girl_lang),
            )
        except Exception as e:  # noqa: BLE001 - any failure must refund the guy
            log.error("Failed to send match to girl %s: %s", girl.telegram_id, e)
            offers.drop(offer_obj.token)
            await _refund_guy_credits(
                bot,
                db,
                guy_telegram_id=guy_telegram_id,
                payment_id=payment_id,
                amount=price,
                lang=lang,
                key="adult.error_refunded",
            )
            return
        offer_obj.message_id = msg.message_id

        # 3. She is now reserved and the guy is told the search has started.
        async with db.session() as session:
            girl_row = await session.get(User, girl.id)
            if girl_row is not None:
                girl_row.status = STATUS_WAITING_ACCEPT
                await session.commit()
        girl_db_id = girl.id
        await notify(bot, guy_telegram_id, t(lang, "adult.searching"))

        # 4. Wait up to the accept window for her decision.
        try:
            await asyncio.wait_for(offer_obj.event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

        if offer_obj.accepted:
            # 5a. Accepted — start the paid session.
            chat = await sessions.start_adult_chat(
                db, guy_telegram_id, girl.telegram_id, language, payment_id, bot=bot
            )
            if chat is None:
                await _release_girl(db, girl_db_id)
                await _refund_guy_credits(
                    bot,
                    db,
                    guy_telegram_id=guy_telegram_id,
                    payment_id=payment_id,
                    amount=price,
                    lang=lang,
                    key="adult.error_refunded",
                )
                return
            minutes = runtime.get_int("session_minutes")
            await notify(
                bot, guy_telegram_id, t(lang, "adult.match_found", minutes=minutes)
            )
            await notify(
                bot,
                girl.telegram_id,
                t(
                    girl_lang,
                    "adult.host_connected",
                    minutes=minutes,
                    min_rating=runtime.get_int("min_rating_for_earning"),
                    percent=runtime.get_int("host_earning_percent"),
                ),
            )
            return

        # 5b. Ignored or timed out — release her and refund the guy.
        log.info(
            "No accept for %s from %s (%s)", guy_telegram_id, girl.telegram_id, language
        )
        await _release_girl(db, girl_db_id)
        await _refund_guy_credits(
            bot,
            db,
            guy_telegram_id=guy_telegram_id,
            payment_id=payment_id,
            amount=price,
            lang=lang,
            key="adult.no_accept_refunded",
        )
    except Exception:  # noqa: BLE001 - never leave a payment stuck
        log.exception("Single search failed for %s", guy_telegram_id)
        if girl_db_id is not None:
            await _release_girl(db, girl_db_id)
        await _refund_guy_credits(
            bot,
            db,
            guy_telegram_id=guy_telegram_id,
            payment_id=payment_id,
            amount=price,
            lang=lang,
            key="adult.error_refunded",
        )
    finally:
        if offer_obj is not None:
            offers.drop(offer_obj.token)
        _active_searches.discard(guy_telegram_id)


async def _charge_credits(
    bot: Bot,
    message: Message,
    session,
    db: Database,
    user: User,
    price: int,
    language: str,
    lang: str,
    preferred_host: int = 0,
) -> bool:
    """Deduct credits and start searching. Never called without a tap."""
    if user.credits < price:
        await message.answer(
            t(lang, "adult.not_enough_credits", price=price, credits=user.credits)
        )
        return False

    user.credits -= price
    await session.commit()
    payment = await payments.record_payment(
        session,
        user_db_id=user.id,
        payload=payments.build_payload(price, language, preferred_host),
        charge_id=None,
        stars=price,
        status=PAYMENT_PAID,
        note="credits",
    )
    await message.answer(
        t(
            lang,
            "adult.paid_credits",
            price=price,
            language=language.upper(),
            credits=user.credits,
        )
    )
    # Mark the search as active *before* spawning so a fast re-tap can't see a
    # window where the lock is unset and double-charge. Run it as a tracked
    # background task (services.tasks.spawn) so the 60s accept window is never
    # garbage-collected or cancelled mid-flight.
    _active_searches.add(user.telegram_id)
    spawn(
        _run_single_search(
            bot,
            db,
            guy_telegram_id=user.telegram_id,
            language=language,
            payment_id=payment.id,
            lang=lang,
            price=price,
            preferred_host_telegram_id=preferred_host or None,
        ),
        name=f"search-{user.telegram_id}",
    )
    return True


async def _send_invoice(
    message: Message,
    price: int,
    language: str,
    lang: str,
    preferred_host: int = 0,
) -> None:
    await message.answer_invoice(
        title=t(lang, "adult.invoice_title"),
        description=t(
            lang,
            "adult.invoice_desc",
            minutes=runtime.get_int("session_minutes"),
            language=language.upper(),
        ),
        payload=payments.build_payload(price, language, preferred_host),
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

    snapshot = await stats.entry_snapshot(session, user)
    online = snapshot["by_language"].get(code, 0)
    price = runtime.get_int("adult_price_stars")

    if online == 0:
        await callback.answer()
        await callback.message.answer(
            t(lang, "adult.no_hosts", language=LANGUAGES[code], online=0)
        )
        return

    # Remember the choice so the payment buttons below use the same language.
    await state.update_data(adult_language=code, adult_host=0)
    await callback.answer()
    await callback.message.answer(
        t(
            lang,
            "adult.confirm",
            language=LANGUAGES[code],
            price=price,
            credits=user.credits,
            minutes=runtime.get_int("session_minutes"),
            online=online,
        ),
        reply_markup=adult_pay_keyboard(lang, price, user.credits >= price),
    )


async def _pay_context(state: FSMContext, user: User) -> tuple[str, int]:
    data = await state.get_data()
    language = str(data.get("adult_language") or user.language or "en")
    try:
        host = int(data.get("adult_host") or 0)
    except (TypeError, ValueError):
        host = 0
    return language, host


@router.callback_query(F.data == "adult:pay:credits")
async def cb_pay_credits(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    from handlers.start import get_or_create_user

    user = await get_or_create_user(session, callback.from_user)
    if await matching.get_active_chat(session, user.id) is not None:
        await callback.answer(t(lang, "adult.already_in_chat"), show_alert=True)
        return

    # Read the chosen language/host *before* clearing state, then drop any stale
    # payment lock so a previously stuck search never blocks a new one.
    language, host = await _pay_context(state, user)
    await _clear_lock(session, state, user)
    if user.telegram_id in _active_searches:
        await callback.answer(t(lang, "adult.already_searching"), show_alert=True)
        return

    await callback.answer()
    await _charge_credits(
        callback.bot,
        callback.message,
        session,
        db,
        user,
        runtime.get_int("adult_price_stars"),
        language,
        lang,
        preferred_host=host,
    )


@router.callback_query(F.data == "adult:pay:stars")
async def cb_pay_stars(
    callback: CallbackQuery, session, state: FSMContext, lang: str
) -> None:
    from handlers.start import get_or_create_user

    user = await get_or_create_user(session, callback.from_user)
    if await matching.get_active_chat(session, user.id) is not None:
        await callback.answer(t(lang, "adult.already_in_chat"), show_alert=True)
        return

    language, host = await _pay_context(state, user)
    await _clear_lock(session, state, user)
    if user.telegram_id in _active_searches:
        await callback.answer(t(lang, "adult.already_searching"), show_alert=True)
        return

    await callback.answer()
    await _send_invoice(
        callback.message,
        runtime.get_int("adult_price_stars"),
        language,
        lang,
        preferred_host=host,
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

    payload = info.invoice_payload or ""

    # ── Tip payment ──────────────────────────────────────────────
    if payload.startswith("tip:"):
        await _handle_tip_payment(message, session, db, info, lang)
        return

    # ── Standard 18+ chat payment ────────────────────────────────
    # Telegram may resend an update — never record the same charge twice.
    if info.telegram_payment_charge_id:
        duplicate = await session.scalar(
            select(Payment.id).where(
                Payment.charge_id == info.telegram_payment_charge_id
            )
        )
        if duplicate is not None:
            return

    user = await get_or_create_user(session, message.from_user)
    parsed = payments.parse_payload(info.invoice_payload)
    language = parsed[1] if parsed is not None else (user.language or "en")
    host_hint = parsed[2] if parsed is not None else 0

    # Paid while already chatting (or already searching)? Credit it back
    # instead of starting a second, overlapping search.
    if (
        await matching.get_active_chat(session, user.id) is not None
        or user.telegram_id in _active_searches
    ):
        user.credits += info.total_amount
        await session.commit()
        await payments.record_payment(
            session,
            user_db_id=user.id,
            payload=info.invoice_payload,
            charge_id=info.telegram_payment_charge_id,
            stars=info.total_amount,
            status=PAYMENT_CREDITED,
            note="paid while busy",
        )
        await message.answer(
            t(lang, "pay.auto_credited", stars=info.total_amount, balance=user.credits)
        )
        return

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
            language=language.upper(),
        )
    )
    # Lock before spawning so a duplicate update can't start two searches.
    _active_searches.add(user.telegram_id)
    spawn(
        _run_single_search(
            message.bot,
            db,
            guy_telegram_id=user.telegram_id,
            language=language,
            payment_id=payment.id,
            lang=lang,
            price=info.total_amount,
            preferred_host_telegram_id=host_hint or None,
        ),
        name=f"search-{user.telegram_id}",
    )


async def _handle_tip_payment(
    message: Message, session, db: Database, info, lang: str
) -> None:
    """Handle a successful tip Stars payment."""
    from handlers.start import get_or_create_user

    user = await get_or_create_user(session, message.from_user)
    chat = await matching.get_active_chat(session, user.id)
    if chat is None or chat.chat_type != CHAT_ADULT:
        # Not in an adult chat — credit the amount back.
        user.credits += info.total_amount
        await session.commit()
        await message.answer(
            t(lang, "pay.auto_credited", stars=info.total_amount, balance=user.credits)
        )
        return

    # Determine who is the receiver (the girl/host).
    receiver_db_id = chat.girl_id if chat.guy_id == user.id else chat.guy_id
    receiver = await session.get(User, receiver_db_id) if receiver_db_id else None
    if receiver is None:
        user.credits += info.total_amount
        await session.commit()
        await message.answer(
            t(lang, "pay.auto_credited", stars=info.total_amount, balance=user.credits)
        )
        return

    stars = info.total_amount
    net = int(stars * 0.9)
    fee = stars - net

    tip = Tip(
        sender_id=user.id,
        receiver_id=receiver.id,
        chat_id=chat.id,
        stars=stars,
        fee=fee,
        net=net,
    )
    session.add(tip)
    await session.commit()

    receiver_lang = receiver.ui_language or "en"
    await notify(
        message.bot,
        receiver.telegram_id,
        t(receiver_lang, "tip.received", stars=stars, net=net),
    )
    await message.answer(t(lang, "tip.sent", stars=stars, net=net))


# --------------------------------------------------------------- host offers
@router.callback_query(F.data.startswith("offer:"))
async def cb_offer(callback: CallbackQuery, lang: str) -> None:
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

    # The waiting search coroutine owns the session/status transition: on Accept
    # it calls sessions.start_adult_chat (which sets IN_CHAT) and on Ignore it
    # refunds the guy. Setting IN_CHAT here would strand the girl if the chat
    # creation then failed.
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
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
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

    price = runtime.get_int("adult_price_stars")
    await state.update_data(adult_language=host.language or "en", adult_host=host_tg)
    await callback.answer()
    await callback.message.answer(
        t(
            lang,
            "adult.confirm",
            language=LANGUAGES.get(host.language, (host.language or "en").upper()),
            price=price,
            credits=user.credits,
            minutes=runtime.get_int("session_minutes"),
            online=await stats.girls_available_count(session, host.language),
        ),
        reply_markup=adult_pay_keyboard(lang, price, user.credits >= price),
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


# ------------------------------------------------------------------ tip system
@router.message(Command("tip"))
async def cmd_tip(message: Message, session, lang: str) -> None:
    """Show tip options during an active adult chat."""
    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return
    chat = await matching.get_active_chat(session, user.id)
    if chat is None or chat.chat_type != CHAT_ADULT:
        await message.answer(t(lang, "tip.no_chat"))
        return
    await message.answer(t(lang, "tip.menu"), reply_markup=tip_amount_keyboard())


@router.callback_query(F.data.startswith("tip:amount:"))
async def cb_tip_amount(callback: CallbackQuery, session, lang: str) -> None:
    """User chose a tip amount — send Stars invoice for tip."""
    try:
        amount = int((callback.data or "").split(":", 2)[-1])
    except (IndexError, ValueError):
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return

    net = int(amount * 0.9)  # 90% to the girl
    await callback.answer()
    await callback.message.answer_invoice(
        title=t(lang, "tip.send_title"),
        description=t(lang, "tip.chose", amount=amount, net=net),
        payload=f"tip:{amount}:{uuid.uuid4().hex[:8]}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=t(lang, "tip.send_title"), amount=amount)],
    )


@router.callback_query(F.data == "tip:menu")
async def cb_tip_menu(callback: CallbackQuery, session, lang: str) -> None:
    """Show tip amount options."""
    user = await matching.get_user(session, callback.from_user.id)
    if user is None:
        await callback.answer(t(lang, "normal.need_start"), show_alert=True)
        return
    chat = await matching.get_active_chat(session, user.id)
    if chat is None or chat.chat_type != CHAT_ADULT:
        await callback.answer(t(lang, "tip.no_chat"), show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(t(lang, "tip.menu"), reply_markup=tip_amount_keyboard())


# The successful_payment handler is merged above (on_successful_payment).
# End of tip system.


