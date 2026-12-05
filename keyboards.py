"""Inline keyboards — all user-facing labels come from the locale files."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from models import ROLE_GIRL
from services.i18n import language_name, t

# Languages used for *matching* hosts (not the UI language).
LANGUAGES = {
    "si": "🇱🇰 Sinhala",
    "en": "🇬🇧 English",
    "id": "🇮🇩 Indonesian",
}


# ------------------------------------------------------------------ onboarding
def terms_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "start.terms_accept"), callback_data="terms:accept")
    builder.adjust(1)
    return builder.as_markup()


def cancel_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "common.cancel"), callback_data="flow:cancel")
    builder.adjust(1)
    return builder.as_markup()


def role_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "start.role_guy"), callback_data="role:guy")
    builder.button(text=t(lang, "start.role_girl"), callback_data="role:girl")
    builder.adjust(2)
    return builder.as_markup()


def ui_language_keyboard(current: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for code in ("en", "si"):
        mark = "✅ " if code == current else ""
        builder.button(
            text=f"{mark}{language_name(code)}", callback_data=f"lang_ui:{code}"
        )
    builder.adjust(2)
    return builder.as_markup()


def main_menu(lang: str, role: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if role == ROLE_GIRL:
        builder.button(text=t(lang, "menu.online"), callback_data="girl:online")
        builder.button(text=t(lang, "menu.offline"), callback_data="girl:offline")
        builder.button(text=t(lang, "menu.earnings"), callback_data="me:earnings")
    else:
        builder.button(text=t(lang, "menu.normal"), callback_data="chat:normal")
        builder.button(text=t(lang, "menu.adult"), callback_data="chat:adult")
        builder.button(text=t(lang, "menu.credits"), callback_data="me:credits")
    builder.button(text=t(lang, "menu.language"), callback_data="menu:language")
    builder.button(text=t(lang, "menu.help"), callback_data="menu:help")
    builder.adjust(2, 1, 2)
    return builder.as_markup()


# ----------------------------------------------------------------- chat flows
def language_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        builder.button(text=label, callback_data=f"lang:{code}")
    builder.button(text="✖️", callback_data="flow:cancel")
    builder.adjust(3, 1)
    return builder.as_markup()


def accept_keyboard(token: str, lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "btn.accept"), callback_data=f"offer:accept:{token}")
    builder.button(text=t(lang, "btn.ignore"), callback_data=f"offer:ignore:{token}")
    builder.adjust(2)
    return builder.as_markup()


def rating_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for stars in range(1, 6):
        builder.button(text="⭐" * stars, callback_data=f"rate:{chat_id}:{stars}")
    builder.adjust(5)
    return builder.as_markup()


def chat_again_keyboard(host_telegram_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄", callback_data=f"again:{host_telegram_id}")
    builder.adjust(1)
    return builder.as_markup()


def credit_choice_keyboard(payment_id: int, lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t(lang, "btn.refund_retry"), callback_data=f"refund:retry:{payment_id}"
    )
    builder.button(
        text=t(lang, "btn.keep_credit"), callback_data=f"refund:credit:{payment_id}"
    )
    builder.adjust(1)
    return builder.as_markup()


# ---------------------------------------------------------------- admin panel
def admin_panel() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Overview", callback_data="adm:overview")
    builder.button(text="💰 Money", callback_data="adm:money")
    builder.button(text="👥 Users", callback_data="adm:users")
    builder.button(text="🛠 Ops", callback_data="adm:ops")
    builder.button(text="✖️ Close", callback_data="admin:close")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def admin_overview() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Dashboard", callback_data="admin:stats")
    builder.button(text="💚 Health", callback_data="admin:health")
    builder.button(text="🕓 Activity log", callback_data="admin:activity")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 1, 1)
    return builder.as_markup()


def admin_money() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💰 Payouts", callback_data="admin:payouts")
    builder.button(text="💳 Transactions", callback_data="admin:transactions")
    builder.button(text="💫 Refund fails", callback_data="admin:refunds")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 1, 1)
    return builder.as_markup()


def admin_users() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👤 User lookup", callback_data="admin:lookup")
    builder.button(text="🚩 Reports", callback_data="admin:reports")
    builder.button(text="🚫 Ban user", callback_data="admin:ban")
    builder.button(text="✅ Unban user", callback_data="admin:unban")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def admin_ops() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔎 Queue", callback_data="admin:queue")
    builder.button(text="📢 Broadcast", callback_data="admin:broadcast")
    builder.button(text="⚙️ Settings", callback_data="admin:settings")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 1, 1)
    return builder.as_markup()


def broadcast_confirm() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Send to everyone", callback_data="broadcast:confirm")
    builder.button(text="✖️ Cancel", callback_data="flow:cancel")
    builder.adjust(1)
    return builder.as_markup()


def broadcast_segments() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👥 All users", callback_data="bcseg:all")
    builder.button(text="🔥 Active 24h", callback_data="bcseg:active")
    builder.button(text="👩 Hosts only", callback_data="bcseg:hosts")
    builder.button(text="👨 Guys only", callback_data="bcseg:guys")
    builder.button(text="✖️ Cancel", callback_data="flow:cancel")
    builder.adjust(2, 2, 1)
    return builder.as_markup()

