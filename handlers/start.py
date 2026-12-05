"""Onboarding: /start, terms gate, role selection, menus, presence, language."""

from __future__ import annotations

import logging
from datetime import date, datetime
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, User as TgUser

from config import is_admin
from keyboards import (
    LANGUAGES,
    credits_keyboard,
    main_menu,
    onboarding_language_keyboard,
    role_keyboard,
    terms_keyboard,
    ui_language_keyboard,
)
from models import (
    ROLE_GIRL,
    ROLE_GUY,
    ROLE_UNKNOWN,
    STATUS_AVAILABLE,
    STATUS_OFFLINE,
    User,
    utcnow,
)
from services import matching, referrals
from services.i18n import language_name, normalize, t
from services.notify import notify
from services.settings import runtime
from states import Onboarding

log = logging.getLogger(__name__)
router = Router(name="start")


def _language_from_tg(tg_user: TgUser) -> str:
    code = (tg_user.language_code or "").lower()
    if code.startswith("si"):
        return "si"
    if code.startswith("id"):
        return "id"
    return "en"


def _ui_language_from_tg(tg_user: TgUser) -> str:
    code = (tg_user.language_code or "").lower()
    if code.startswith("si"):
        return "si"
    if code.startswith("en"):
        return "en"
    return runtime.get_str("default_ui_language")


async def get_or_create_user(session, tg_user: TgUser) -> User:
    user = await matching.get_user(session, tg_user.id)
    if user is not None:
        return user

    user = User(
        telegram_id=tg_user.id,
        username=tg_user.username,
        full_name=tg_user.full_name,
        language=_language_from_tg(tg_user),
        ui_language=_ui_language_from_tg(tg_user),
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    log.info("New user %s (ui=%s)", user.telegram_id, user.ui_language)
    return user


async def send_home(message: Message, user: User, lang: str) -> None:
    if user.role == ROLE_GIRL:
        status = t(lang, "start.status_online") if user.is_online else t(
            lang, "start.status_offline"
        )
        body = t(
            lang,
            "start.welcome_girl",
            status=status,
            total=user.total_earnings,
            credits=user.credits,
        )
    else:
        body = t(lang, "start.welcome_guy", credits=user.credits)

    admin_hint = t(lang, "start.admin_hint") if is_admin(user.telegram_id) else ""
    await message.answer(
        t(
            lang,
            "start.welcome",
            name=escape(user.full_name or "there"),
            body=body,
            admin_hint=admin_hint,
        ),
        reply_markup=main_menu(lang, user.role),
    )


async def send_onboarding(message: Message, user: User, lang: str) -> None:
    """Terms → role → DOB → language → home. Shared by /start and the channel gate."""
    if user.terms_accepted_at is None:
        await message.answer(t(lang, "start.terms"), reply_markup=terms_keyboard(lang))
        return
    if user.role == ROLE_UNKNOWN:
        await message.answer(
            t(lang, "start.role_prompt"), reply_markup=role_keyboard(lang)
        )
        return
    # Age verified during signup for everyone.
    if user.age_confirmed_at is None:
        from keyboards import cancel_keyboard
        await message.answer(
            t(lang, "onboard.dob_prompt"), reply_markup=cancel_keyboard(lang)
        )
        return
    # Language selected during signup.
    if user.language_set_at is None:
        await message.answer(
            t(lang, "onboard.lang_prompt"),
            reply_markup=onboarding_language_keyboard(user.language),
        )
        return
    await send_home(message, user, lang)


def _parse_dob(text: str) -> date | None:
    """Parse a DD/MM/YYYY date string."""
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


async def _register_referral(
    bot, session, user: User, payload: str | None
) -> None:
    """Handle ``/start ref_<telegram_id>`` deep links."""
    arg = (payload or "").strip()
    if not arg.lower().startswith("ref"):
        return
    raw = arg[3:].lstrip("_").strip()
    if not raw.isdigit():
        return

    referrer, amount = await referrals.register(session, user, int(raw))
    if referrer is None or not amount:
        return

    await notify(
        bot,
        referrer.telegram_id,
        t(
            referrer.ui_language,
            "referral.reward_count",
            amount=amount,
            count=await referrals.referral_count(session, referrer.id),
        ),
    )


@router.message(CommandStart())
async def cmd_start(
    message: Message, command: CommandObject, session, state: FSMContext, lang: str
) -> None:
    await state.clear()

    existing = await matching.get_user(session, message.from_user.id)
    user = existing or await get_or_create_user(session, message.from_user)

    if existing is None and command.args:
        await _register_referral(message.bot, session, user, command.args)

    await send_onboarding(message, user, lang)


@router.callback_query(F.data == "terms:accept")
async def cb_terms_accept(callback: CallbackQuery, session, state: FSMContext, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    if user.terms_accepted_at is None:
        user.terms_accepted_at = utcnow()
        await session.commit()
    await callback.answer(t(lang, "start.terms_accepted"))

    if user.role == ROLE_UNKNOWN:
        await callback.message.answer(
            t(lang, "start.role_prompt"), reply_markup=role_keyboard(lang)
        )
    else:
        from keyboards import cancel_keyboard
        await state.set_state(Onboarding.waiting_dob)
        await callback.message.answer(
            t(lang, "onboard.dob_prompt"), reply_markup=cancel_keyboard(lang)
        )


@router.callback_query(F.data.startswith("role:"))
async def cb_role(callback: CallbackQuery, session, state: FSMContext, lang: str) -> None:
    role = (callback.data or "").split(":", 1)[-1]
    if role not in {ROLE_GUY, ROLE_GIRL}:
        await callback.answer("❌")
        return

    user = await get_or_create_user(session, callback.from_user)
    user.role = role
    if role == ROLE_GIRL:
        user.is_online = False
        user.status = STATUS_OFFLINE
    await session.commit()

    await callback.answer(t(lang, "start.role_saved"))
    hint = t(lang, "start.role_girl_hint" if role == ROLE_GIRL else "start.role_guy_hint")
    await callback.message.answer(hint)

    from keyboards import cancel_keyboard
    await state.set_state(Onboarding.waiting_dob)
    await callback.message.answer(
        t(lang, "onboard.dob_prompt"), reply_markup=cancel_keyboard(lang)
    )


# --------------------------------------------------------- onboarding: DOB
@router.message(Onboarding.waiting_dob, F.text)
async def onboard_handle_dob(
    message: Message, session, state: FSMContext, lang: str
) -> None:
    user = await get_or_create_user(session, message.from_user)
    dob = _parse_dob(message.text or "")
    if dob is None:
        await message.answer(t(lang, "onboard.dob_bad"))
        return

    age = _age(dob)
    if age < 18:
        user.is_banned = True
        user.ban_reason = "underage (self-declared DOB during signup)"
        await session.commit()
        await state.clear()
        await message.answer(t(lang, "onboard.underage"))
        from services.notify import notify_admins
        await notify_admins(
            message.bot,
            "🚫 <b>Underage block (signup)</b>\n"
            f"User: <code>{user.telegram_id}</code>\nDOB: {dob.strftime('%d/%m/%Y')}",
        )
        return

    user.birth_year = dob.year
    user.age_confirmed_at = utcnow()
    await session.commit()
    await state.clear()

    await message.answer(t(lang, "onboard.verified", age=age))
    await message.answer(
        t(lang, "onboard.lang_prompt"),
        reply_markup=onboarding_language_keyboard(user.language),
    )


# --------------------------------------------------------- onboarding: Language
@router.callback_query(F.data.startswith("onboard:lang:"))
async def onboard_set_language(
    callback: CallbackQuery, session, lang: str
) -> None:
    code = (callback.data or "").split(":")[-1]
    if code not in LANGUAGES:
        await callback.answer(t(lang, "adult.bad_request"), show_alert=True)
        return

    user = await get_or_create_user(session, callback.from_user)
    user.language = code
    user.language_set_at = utcnow()
    await session.commit()

    saved = t(lang, "onboard.lang_saved", name=language_name(code))
    await callback.answer(saved)
    await send_home(callback.message, user, lang)


# ------------------------------------------------------------------ basic cmds
@router.message(Command("help"))
async def cmd_help(message: Message, lang: str) -> None:
    text = t(lang, "start.help")
    if is_admin(message.from_user.id):
        text += t(lang, "start.help_admin")
    await message.answer(text)


@router.message(Command("id"))
async def cmd_id(message: Message, lang: str) -> None:
    await message.answer(
        t(lang, "start.id", user_id=message.from_user.id, chat_id=message.chat.id)
    )


@router.message(Command("ping"))
async def cmd_ping(message: Message, lang: str) -> None:
    sent = await message.answer("🏓 …")
    delta = (utcnow() - message.date).total_seconds() * 1000
    await sent.edit_text(t(lang, "start.ping", ms=delta))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, session, state: FSMContext, lang: str) -> None:
    await state.clear()
    user = await matching.get_user(session, message.from_user.id)
    if user is not None:
        await matching.dequeue(session, user.id)
        user.status = (
            STATUS_AVAILABLE
            if (user.role == ROLE_GIRL and user.is_online)
            else STATUS_OFFLINE
        )
        await session.commit()
    await message.answer(t(lang, "start.cancelled"))


# ------------------------------------------------------------------- language
@router.message(Command("language"))
async def cmd_language(message: Message, session, lang: str) -> None:
    user = await get_or_create_user(session, message.from_user)
    await message.answer(
        t(lang, "start.lang_prompt"),
        reply_markup=ui_language_keyboard(user.ui_language),
    )


@router.callback_query(F.data == "menu:language")
async def cb_menu_language(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()
    await callback.message.answer(
        t(lang, "start.lang_prompt"),
        reply_markup=ui_language_keyboard(user.ui_language),
    )


@router.callback_query(F.data.startswith("lang_ui:"))
async def cb_set_language(callback: CallbackQuery, session, lang: str) -> None:
    code = normalize((callback.data or "").split(":", 1)[-1])
    user = await get_or_create_user(session, callback.from_user)
    user.ui_language = code
    await session.commit()

    saved = t(code, "start.lang_saved", name=language_name(code))
    await callback.answer(saved)
    await callback.message.answer(saved, reply_markup=main_menu(code, user.role))


# ---------------------------------------------------------------------- menus
@router.callback_query(F.data == "menu:help")
async def cb_help(callback: CallbackQuery, lang: str) -> None:
    await callback.answer()
    text = t(lang, "start.help")
    if is_admin(callback.from_user.id):
        text += t(lang, "start.help_admin")
    await callback.message.answer(text)


@router.callback_query(F.data == "me:credits")
async def cb_credits(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()
    await callback.message.answer(
        t(
            lang,
            "credits.text",
            credits=user.credits,
            price=runtime.get_int("adult_price_stars"),
        ),
        reply_markup=credits_keyboard(lang),
    )


@router.callback_query(F.data == "menu:home")
async def cb_menu_home(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    await callback.answer()
    await send_home(callback.message, user, lang)


@router.callback_query(F.data == "flow:cancel")
async def cb_flow_cancel(
    callback: CallbackQuery, session, state: FSMContext, lang: str
) -> None:
    await state.clear()
    user = await matching.get_user(session, callback.from_user.id)
    if user is not None:
        await matching.dequeue(session, user.id)
        user.status = (
            STATUS_AVAILABLE
            if (user.role == ROLE_GIRL and user.is_online)
            else STATUS_OFFLINE
        )
        await session.commit()

    await callback.answer(t(lang, "common.cancel"))
    try:
        await callback.message.delete()
    except Exception:  # message may be too old to delete
        pass


