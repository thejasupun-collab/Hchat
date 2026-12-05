"""18+ flow: age gate → language → payment → broadcast match → session.

Matching is a *broadcast*: a paid request is offered to every online, available
girl at once and the first girl to tap Accept wins the session (see the
broadcast engine below). Nobody accepting inside the window refunds the guy.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from datetime import date, datetime

from aiocryptopay import AioCryptoPay
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from sqlalchemy import select

import config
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
# every failure path in ``_run_broadcast_search`` performs.
_active_searches: set[int] = set()
# Fallback timeout when the admin setting is missing/zero.
SEARCH_TIMEOUT_SECONDS = 60
# CryptoBot invoice handling.
CRYPTO_INVOICE_TTL_SECONDS = 900  # invoice lifetime (15 min)
CRYPTO_POLL_INTERVAL_SECONDS = 5
CRYPTO_POLL_TIMEOUT_SECONDS = 1000  # outlast the TTL so we catch the final state
# Guys with a crypto invoice currently being created/polled (anti-spam).
_crypto_inflight: set[int] = set()
# How often the broadcast loop re-scans for girls who just came online.
BROADCAST_INTERVAL_SECONDS = 10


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


# --------------------------------------------------------------- broadcast engine
#
# The 18+ matcher no longer picks a single girl up front. When a guy pays we
# BROADCAST the Accept/Ignore offer to *every* online, available girl at once
# and the first one to tap Accept wins:
#
#   1. ``_run_broadcast_search`` offers the request to all available girls and
#      stores each ``message_id`` in ``active_requests[guy_id]["message_ids"]``.
#   2. A 10-second background loop keeps offering it to girls who come online
#      during the 60-second window.
#   3. The first Accept deletes the offer from every other girl, starts the
#      chat and cancels the loop.
#   4. If nobody accepts in time the guy is refunded, every offer message is
#      deleted and he is told — a paid search can never get stuck.
#
# ``active_requests`` is the in-memory source of truth for an in-flight
# broadcast, keyed by the guy's Telegram id:
#
#   active_requests[guy_id] = {
#       "guy_telegram_id": int,
#       "message_ids": {girl_telegram_id: message_id},
#       "declined": set[int],          # girls who tapped Ignore
#       "accepted": bool,              # True once a girl wins the session
#       "event": asyncio.Event,        # fired when the search ends
#       "task": asyncio.Task | None,   # the 10s "new girls" loop
#       "search_id": str,
#       "language": str,
#       "payment_id": int | None,
#       "price": int,
#       "lang": str,
#   }
active_requests: dict[int, dict] = {}


async def _safe_delete_message(bot: Bot, chat_id: int, message_id: int) -> None:
    """Delete one offer message; a girl who blocked the bot must never crash us."""
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as e:  # noqa: BLE001 - blocked / deleted chat is expected
        log.info("Could not delete offer %s for %s: %s", message_id, chat_id, e)


async def _delete_offer_messages(
    bot: Bot, request: dict, *, keep: int | None = None
) -> None:
    """Delete the stored Accept/Ignore message from every girl in ``request``.

    ``keep`` skips one girl (the winner) so her message can stay as proof she
    took the session; every other deletion is exception-safe.
    """
    for girl_telegram_id, message_id in list(request["message_ids"].items()):
        if keep is not None and girl_telegram_id == keep:
            continue
        await _safe_delete_message(bot, girl_telegram_id, message_id)


async def _available_girls(
    db: Database, language: str, exclude: set[int]
) -> list[User]:
    """Every ``role='girl' AND is_online AND status='available'`` girl."""
    async with db.session() as session:
        return await matching.get_all_available_hosts(session, language, exclude)


async def _send_broadcast_offer(
    bot: Bot, girl: User, request: dict, timeout: int
) -> bool:
    """Send one Accept/Ignore offer and record its message id on the request."""
    girl_lang = girl.ui_language or "en"
    offer_obj = offers.create(
        request["guy_telegram_id"],
        girl.telegram_id,
        request["language"],
        search_id=request["search_id"],
    )
    try:
        msg = await bot.send_message(
            girl.telegram_id,
            t(
                girl_lang,
                "adult.offer_prompt",
                language=request["language"].upper(),
                timeout=timeout,
            ),
            reply_markup=accept_keyboard(offer_obj.token, girl_lang),
        )
    except Exception as e:  # noqa: BLE001 - a blocked girl must never crash us
        log.error("Broadcast offer to girl %s failed: %s", girl.telegram_id, e)
        offers.drop(offer_obj.token)
        return False
    offer_obj.message_id = msg.message_id
    request["message_ids"][girl.telegram_id] = msg.message_id
    return True


async def _broadcast_to_new_girls(
    bot: Bot, db: Database, request: dict, timeout: int
) -> int:
    """Offer the request to every available girl not already invited."""
    exclude = set(request["message_ids"]) | request["declined"] | {
        request["guy_telegram_id"]
    }
    girls = await _available_girls(db, request["language"], exclude)
    delivered = 0
    for girl in girls:
        if await _send_broadcast_offer(bot, girl, request, timeout):
            delivered += 1
    return delivered


async def _broadcast_new_girls_loop(bot: Bot, db: Database, request: dict) -> None:
    """Every 10s for the accept window: invite girls who just came online."""
    timeout = runtime.get_int("accept_timeout_seconds") or SEARCH_TIMEOUT_SECONDS
    guy_telegram_id = request["guy_telegram_id"]
    elapsed = 0
    try:
        while elapsed < timeout:
            await asyncio.sleep(BROADCAST_INTERVAL_SECONDS)
            elapsed += BROADCAST_INTERVAL_SECONDS
            if guy_telegram_id not in active_requests or request["accepted"]:
                return
            sent = await _broadcast_to_new_girls(bot, db, request, timeout)
            if sent:
                log.info(
                    "Broadcast loop offered %s to %d new girl(s)",
                    guy_telegram_id,
                    sent,
                )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the loop must never die loudly
        log.exception("Broadcast loop failed for %s", guy_telegram_id)


def _end_request(guy_telegram_id: int, request: dict) -> None:
    """Cancel the 10s loop, forget the guy and wake the waiting coroutine."""
    task = request.get("task")
    if task is not None and not task.done():
        task.cancel()
    active_requests.pop(guy_telegram_id, None)
    event = request.get("event")
    if event is not None:
        event.set()


async def _girl_language(db: Database, telegram_id: int) -> str:
    """UI language of a girl, for delivering the 'client connected' notice."""
    async with db.session() as session:
        girl = await matching.get_user(session, telegram_id)
    return (girl.ui_language if girl is not None else None) or "en"


async def _resolve_accept(
    bot: Bot, db: Database, request: dict, girl_telegram_id: int
) -> None:
    """One girl tapped Accept: delete every other offer and start the chat.

    Called from the ``offer:accept:`` callback. If the chat cannot be created
    the guy is refunded, so a failed accept never costs him credits.
    """
    guy_telegram_id = request["guy_telegram_id"]
    # 1. DELETE the request message from ALL OTHER girls (exception-safe).
    await _delete_offer_messages(bot, request, keep=girl_telegram_id)
    request["message_ids"].pop(girl_telegram_id, None)

    # 2. Set her to in_chat + create the Chat record + start the 30-min timer.
    chat = await sessions.start_adult_chat(
        db,
        guy_telegram_id,
        girl_telegram_id,
        request["language"],
        request["payment_id"],
        bot=bot,
    )
    if chat is None:
        await _refund_guy_credits(
            bot,
            db,
            guy_telegram_id=guy_telegram_id,
            payment_id=request["payment_id"],
            amount=request["price"],
            lang=request["lang"],
            key="adult.error_refunded",
        )
    else:
        # 3. Notify both sides that the session is live.
        minutes = runtime.get_int("session_minutes")
        await notify(
            bot,
            guy_telegram_id,
            t(request["lang"], "adult.match_found", minutes=minutes),
        )
        await notify(
            bot,
            girl_telegram_id,
            t(
                await _girl_language(db, girl_telegram_id),
                "adult.host_connected",
                minutes=minutes,
                min_rating=runtime.get_int("min_rating_for_earning"),
                percent=runtime.get_int("host_earning_percent"),
            ),
        )

    # 4. Cancel the loop and drop the guy from active_requests.
    _end_request(guy_telegram_id, request)


async def _resolve_timeout(bot: Bot, db: Database, request: dict) -> None:
    """Nobody accepted: delete every offer message and refund the guy."""
    guy_telegram_id = request["guy_telegram_id"]
    await _delete_offer_messages(bot, request)
    request["message_ids"].clear()
    await _refund_guy_credits(
        bot,
        db,
        guy_telegram_id=guy_telegram_id,
        payment_id=request["payment_id"],
        amount=request["price"],
        lang=request["lang"],
        key="adult.no_accept_refunded",
    )
    _end_request(guy_telegram_id, request)


async def _run_broadcast_search(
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
    """Offer the paid request to EVERY available girl; the first Accept wins.

    The whole 18+ engine: broadcast -> 10s loop for newcomers -> wait the accept
    window. On Accept the callback (``_resolve_accept``) starts the chat; on
    timeout ``_resolve_timeout`` refunds the guy. Either way the guy is never
    left charged without a partner.

    ``preferred_host_telegram_id`` is kept for the "chat again" button but is
    not special-cased here: a broadcast already reaches every available girl.
    """
    _active_searches.add(guy_telegram_id)
    timeout = runtime.get_int("accept_timeout_seconds") or SEARCH_TIMEOUT_SECONDS
    search_id = secrets.token_hex(6)
    request: dict = {
        "guy_telegram_id": guy_telegram_id,
        "message_ids": {},
        "declined": set(),
        "accepted": False,
        "event": asyncio.Event(),
        "task": None,
        "search_id": search_id,
        "language": language,
        "payment_id": payment_id,
        "price": price,
        "lang": lang,
    }
    active_requests[guy_telegram_id] = request
    loop_task: asyncio.Task | None = None

    try:
        # 1. Initial broadcast to ALL available girls.
        await _broadcast_to_new_girls(bot, db, request, timeout)
        if not request["message_ids"]:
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

        # 2. Reassure the guy, then keep looking for girls who come online.
        await notify(bot, guy_telegram_id, t(lang, "adult.searching"))
        loop_task = spawn(
            _broadcast_new_girls_loop(bot, db, request),
            name=f"broadcast-{guy_telegram_id}",
        )
        request["task"] = loop_task

        # 3. Wait for the first Accept (fired by the callback) or the timeout.
        try:
            await asyncio.wait_for(request["event"].wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

        if request["accepted"]:
            return  # the callback already started the chat and cleaned up

        # 4. Nobody accepted — refund + delete every offer.
        await _resolve_timeout(bot, db, request)
    except Exception:  # noqa: BLE001 - never leave a payment stuck
        log.exception("Broadcast search failed for %s", guy_telegram_id)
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
        if loop_task is not None and not loop_task.done():
            loop_task.cancel()
        for offer_obj in offers.get_by_search(search_id):
            offers.drop(offer_obj.token)
        active_requests.pop(guy_telegram_id, None)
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
        _run_broadcast_search(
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


def _stars_to_usdt(stars: int) -> float:
    """Convert a Stars price to USDT (100 Stars ≈ 1 USDT by default)."""
    return round(stars / max(1, config.CREDITS_PER_USDT), 2)


def _crypto_token() -> str:
    return (config.CRYPTO_PAY_TOKEN or "").strip()


async def _start_paid_search_crypto(
    bot: Bot,
    db: Database,
    *,
    guy_telegram_id: int,
    invoice_id: int,
    language: str,
    host_hint: int,
    price: int,
    lang: str,
) -> None:
    """A crypto invoice was paid: verify, record it and start matching.

    Idempotent on ``charge_id`` so a slow/overlapping poll can never charge a
    guy twice for the same invoice.
    """
    charge_id = f"crypto:{invoice_id}"
    async with db.session() as session:
        guy = await matching.get_user(session, guy_telegram_id)
        if guy is None:
            return
        duplicate = await session.scalar(
            select(Payment.id).where(Payment.charge_id == charge_id)
        )
        if duplicate is not None:
            return
        busy = (
            await matching.get_active_chat(session, guy.id) is not None
            or guy_telegram_id in _active_searches
        )
        payment = await payments.record_payment(
            session,
            user_db_id=guy.id,
            payload=payments.build_payload(price, language, host_hint),
            charge_id=charge_id,
            stars=price,
            status=PAYMENT_CREDITED if busy else PAYMENT_PAID,
            note="crypto: paid while busy" if busy else "crypto",
        )
        if busy:
            guy.credits += price
            balance = guy.credits
            await session.commit()
            await notify(
                bot,
                guy_telegram_id,
                t(lang, "pay.auto_credited", stars=price, balance=balance),
            )
            return
        payment_id = payment.id

    await notify(
        bot,
        guy_telegram_id,
        t(lang, "adult.payment_received", stars=price, language=language.upper()),
    )
    _active_searches.add(guy_telegram_id)
    spawn(
        _run_broadcast_search(
            bot,
            db,
            guy_telegram_id=guy_telegram_id,
            language=language,
            payment_id=payment_id,
            lang=lang,
            price=price,
            preferred_host_telegram_id=host_hint or None,
        ),
        name=f"search-{guy_telegram_id}",
    )


async def _poll_crypto_invoice(
    bot: Bot,
    db: Database,
    *,
    invoice_id: int,
    guy_telegram_id: int,
    language: str,
    host_hint: int,
    price: int,
    lang: str,
) -> None:
    """Poll a CryptoBot invoice until paid/expired, then start matching."""
    try:
        deadline = asyncio.get_running_loop().time() + CRYPTO_POLL_TIMEOUT_SECONDS
        paid = False
        async with AioCryptoPay(token=_crypto_token()) as client:
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(CRYPTO_POLL_INTERVAL_SECONDS)
                try:
                    invoice = await client.get_invoices(invoice_ids=invoice_id)
                except Exception:  # noqa: BLE001 - transient error, keep polling
                    log.exception("Crypto invoice #%s poll failed", invoice_id)
                    continue
                if invoice is None:
                    continue
                status = str(invoice.status)
                if status == "paid":
                    paid = True
                    break
                if status == "expired":
                    await notify(bot, guy_telegram_id, t(lang, "adult.crypto_expired"))
                    return
        if not paid:
            await notify(bot, guy_telegram_id, t(lang, "adult.crypto_timeout"))
            return
        await _start_paid_search_crypto(
            bot,
            db,
            guy_telegram_id=guy_telegram_id,
            invoice_id=invoice_id,
            language=language,
            host_hint=host_hint,
            price=price,
            lang=lang,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - never lose a paid invoice silently
        log.exception("Crypto invoice watcher crashed for #%s", invoice_id)
    finally:
        _crypto_inflight.discard(guy_telegram_id)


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
        reply_markup=adult_pay_keyboard(lang, price),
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


@router.callback_query(F.data == "adult:pay:crypto")
async def cb_pay_crypto(
    callback: CallbackQuery, session, state: FSMContext, db: Database, lang: str
) -> None:
    """Create a CryptoBot USDT invoice (100 credits ≈ 1 USDT) and poll it."""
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

    if not _crypto_token():
        await callback.answer()
        await callback.message.answer(t(lang, "adult.crypto_disabled"))
        return
    if user.telegram_id in _crypto_inflight:
        await callback.answer(t(lang, "adult.already_searching"), show_alert=True)
        return

    price = runtime.get_int("adult_price_stars")
    usdt_amount = _stars_to_usdt(price)
    _crypto_inflight.add(user.telegram_id)
    try:
        async with AioCryptoPay(token=_crypto_token()) as client:
            invoice = await client.create_invoice(
                asset="USDT",
                amount=usdt_amount,
                currency_type="crypto",
                description=f"Hchat 18+ chat · {language.upper()}",
                payload=f"adultcrypto:{user.telegram_id}:{language}:{host}",
                expires_in=CRYPTO_INVOICE_TTL_SECONDS,
            )
    except Exception:  # noqa: BLE001
        _crypto_inflight.discard(user.telegram_id)
        log.exception("Could not create crypto invoice for %s", user.telegram_id)
        await callback.answer()
        await callback.message.answer(t(lang, "adult.crypto_error"))
        return

    await callback.answer()
    pay_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "adult.crypto_button", usdt=usdt_amount),
                    url=invoice.bot_invoice_url,
                )
            ]
        ]
    )
    await callback.message.answer(
        t(lang, "adult.crypto_invoice", usdt=usdt_amount), reply_markup=pay_kb
    )
    spawn(
        _poll_crypto_invoice(
            callback.bot,
            db,
            invoice_id=invoice.invoice_id,
            guy_telegram_id=user.telegram_id,
            language=language,
            host_hint=host,
            price=price,
            lang=lang,
        ),
        name=f"crypto-{user.telegram_id}",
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
        _run_broadcast_search(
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
async def _clear_offer_markup(callback: CallbackQuery) -> None:
    """Remove the Accept/Ignore buttons from a tapped offer (best-effort)."""
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # message may be too old to edit
        pass


@router.callback_query(F.data.startswith("offer:"))
async def cb_offer(callback: CallbackQuery, db: Database, lang: str) -> None:
    """Handle a girl tapping Accept / Ignore on a broadcast offer."""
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

    guy_telegram_id = offer.guy_telegram_id
    girl_telegram_id = offer.host_telegram_id
    request = active_requests.get(guy_telegram_id)

    # ── Ignore: drop this girl from the broadcast and remove her message ──
    if action != "accept":
        if not offer.decide(False):
            await callback.answer(t(lang, "adult.already_decided"))
            return
        await callback.answer(t(lang, "adult.ignored"))
        await _clear_offer_markup(callback)
        if request is not None:
            request["declined"].add(girl_telegram_id)
            message_id = request["message_ids"].pop(girl_telegram_id, None)
            if message_id is not None:
                await _safe_delete_message(callback.bot, girl_telegram_id, message_id)
        return

    # ── Accept: the FIRST girl wins the session ──────────────────────────
    if request is None:
        await callback.answer(t(lang, "adult.offer_expired"), show_alert=True)
        return
    if request["accepted"]:
        await callback.answer(t(lang, "adult.already_accepted"), show_alert=True)
        return
    if not offer.decide(True):
        await callback.answer(t(lang, "adult.already_decided"))
        return
    request["accepted"] = True
    await callback.answer(t(lang, "adult.accepted"))
    await _clear_offer_markup(callback)
    await _resolve_accept(callback.bot, db, request, girl_telegram_id)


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
        reply_markup=adult_pay_keyboard(lang, price),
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


