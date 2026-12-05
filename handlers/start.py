"""Onboarding: /start, role selection, menus."""

from __future__ import annotations

import logging
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, User as TgUser

from config import is_admin
from keyboards import main_menu, role_keyboard
from models import ROLE_GIRL, ROLE_GUY, ROLE_UNKNOWN, User
from services import matching
from services.i18n import language_name, normalize, t
from services.settings import runtime

log = logging.getLogger(__name__)
router = Router(name="start")


async def get_or_create_user(session, tg_user: TgUser) -> User:
    """Fetch user from DB or create a new record."""
    user = await matching.get_user(session, tg_user.id)
    if user is not None:
        return user

    code = (tg_user.language_code or "").lower()
    language = "si" if code.startswith("si") else ("id" if code.startswith("id") else "en")
    ui_language = "si" if code.startswith("si") else ("en" if code.startswith("en") else "en")

    user = User(
        telegram_id=tg_user.id,
        username=tg_user.username,
        full_name=tg_user.full_name,
        language=language,
        ui_language=ui_language,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    log.info("New user %s (ui=%s)", user.telegram_id, user.ui_language)
    return user


async def send_home(message: Message, user: User, lang: str) -> None:
    """Send the main menu."""
    if user.role == ROLE_GIRL:
        body = t(lang, "start.welcome_girl", total=user.total_earnings, credits=user.credits)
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
    """Show role prompt if unknown, otherwise show home."""
    if user.role == ROLE_UNKNOWN:
        await message.answer(t(lang, "start.role_prompt"), reply_markup=role_keyboard(lang))
        return
    await send_home(message, user, lang)


@router.message(CommandStart())
async def cmd_start(
    message: Message, command: CommandObject, session, state: FSMContext, lang: str
) -> None:
    await state.clear()

    existing = await matching.get_user(session, message.from_user.id)
    user = existing or await get_or_create_user(session, message.from_user)

    if existing is None and command.args:
        from services import referrals
        from services.notify import notify

        arg = (command.args or "").strip()
        if arg.lower().startswith("ref"):
            raw = arg[3:].lstrip("_").strip()
            if raw.isdigit():
                referrer, amount = await referrals.register(session, user, int(raw))
                if referrer is not None and amount:
                    await notify(
                        message.bot,
                        referrer.telegram_id,
                        t(
                            referrer.ui_language,
                            "referral.reward_count",
                            amount=amount,
                            count=await referrals.referral_count(session, referrer.id),
                        ),
                    )

    await send_onboarding(message, user, lang)


@router.callback_query(F.data.startswith("role:"))
async def cb_role(callback: CallbackQuery, session, lang: str) -> None:
    role = (callback.data or "").split(":", 1)[-1]
    if role not in {ROLE_GUY, ROLE_GIRL}:
        await callback.answer("❌")
        return

    user = await get_or_create_user(session, callback.from_user)
    user.role = role
    await session.commit()

    await callback.answer(t(lang, "start.role_saved"))
    hint = t(lang, "start.role_girl_hint" if role == ROLE_GIRL else "start.role_guy_hint")
    await callback.message.answer(hint)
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
    from models import utcnow
    delta = (utcnow() - message.date).total_seconds() * 1000
    await sent.edit_text(t(lang, "start.ping", ms=delta))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, session, state: FSMContext, lang: str) -> None:
    await state.clear()
    user = await matching.get_user(session, message.from_user.id)
    if user is not None:
        await matching.dequeue(session, user.id)
        from models import STATUS_AVAILABLE, STATUS_OFFLINE
        user.status = STATUS_AVAILABLE if (user.role == ROLE_GIRL and user.is_online) else STATUS_OFFLINE
        await session.commit()
    await message.answer(t(lang, "start.cancelled"))


# ------------------------------------------------------------------- language
@router.message(Command("language"))
async def cmd_language(message: Message, session, lang: str) -> None:
    user = await get_or_create_user(session, message.from_user)
    from keyboards import ui_language_keyboard
    await message.answer(
        t(lang, "start.lang_prompt"),
        reply_markup=ui_language_keyboard(user.ui_language),
    )


@router.callback_query(F.data == "menu:language")
async def cb_menu_language(callback: CallbackQuery, session, lang: str) -> None:
    user = await get_or_create_user(session, callback.from_user)
    from keyboards import ui_language_keyboard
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
    from keyboards import credits_keyboard
    await callback.answer()
    await callback.message.answer(
        t(lang, "credits.text", credits=user.credits, price=runtime.get_int("adult_price_stars")),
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
        from models import STATUS_AVAILABLE, STATUS_OFFLINE
        user.status = STATUS_AVAILABLE if (user.role == ROLE_GIRL and user.is_online) else STATUS_OFFLINE
        await session.commit()

    await callback.answer(t(lang, "common.cancel"))
    try:
        await callback.message.delete()
    except Exception:
        pass
