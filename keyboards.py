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


def onboarding_language_keyboard(current: str = "") -> InlineKeyboardMarkup:
    """Language selection during signup (before main menu)."""
    builder = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        mark = "✅ " if code == current else ""
        builder.button(text=f"{mark}{label}", callback_data=f"onboard:lang:{code}")
    builder.adjust(3)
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
    """Everyone is a user; the 💰 Earn entry only shows for girls."""
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "menu.normal"), callback_data="chat:normal")
    builder.button(text=t(lang, "menu.adult"), callback_data="chat:adult")
    builder.button(text=t(lang, "menu.credits"), callback_data="me:credits")
    builder.button(text=t(lang, "menu.referral"), callback_data="menu:referral")
    if role == ROLE_GIRL:
        builder.button(text=t(lang, "menu.earn"), callback_data="girl:earn")
    builder.button(text=t(lang, "menu.language"), callback_data="menu:language")
    builder.button(text=t(lang, "menu.help"), callback_data="menu:help")
    builder.adjust(2, 2, 2, 1)
    return builder.as_markup()


def earn_menu(lang: str, online: bool, price_stars: int = 0) -> InlineKeyboardMarkup:
    """Girls' 18+ side: go online, see earnings, change match language."""
    builder = InlineKeyboardBuilder()
    if online:
        builder.button(text=t(lang, "menu.offline"), callback_data="girl:offline")
    else:
        builder.button(text=t(lang, "menu.online"), callback_data="girl:online")
    builder.button(text=t(lang, "menu.earnings"), callback_data="me:earnings")
    builder.button(text=t(lang, "menu.match_language"), callback_data="girl:lang")
    if price_stars:
        builder.button(text=f"💲 {price_stars}⭐", callback_data="girl:noop")
    builder.button(text=t(lang, "menu.set_price"), callback_data="girl:setprice")
    builder.button(text=t(lang, "menu.home"), callback_data="menu:home")
    builder.adjust(2, 1, 1, 1, 1)
    return builder.as_markup()


def girl_language_keyboard(current: str = "") -> InlineKeyboardMarkup:
    """Mandatory first step before a girl can go online."""
    builder = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        mark = "✅ " if code == current else ""
        builder.button(text=f"{mark}{label}", callback_data=f"girl:lang:{code}")
    builder.button(text="✖️", callback_data="flow:cancel")
    builder.adjust(3, 1)
    return builder.as_markup()


def adult_entry_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "btn.continue"), callback_data="adult:continue")
    builder.button(text=t(lang, "common.cancel"), callback_data="flow:cancel")
    builder.adjust(1)
    return builder.as_markup()


def adult_pay_keyboard(lang: str, price: int) -> InlineKeyboardMarkup:
    """18+ payment choice: Stars, Crypto, or Credits."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t(lang, "btn.pay_stars", price=price), callback_data="adult:pay:stars"
    )
    builder.button(text=t(lang, "btn.pay_crypto"), callback_data="adult:pay:crypto")
    builder.button(text=t(lang, "btn.pay_credits"), callback_data="adult:pay:credits")
    builder.button(text=t(lang, "common.cancel"), callback_data="flow:cancel")
    builder.adjust(1)
    return builder.as_markup()


def join_gate_keyboard(lang: str, url: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "gate.join"), url=url)
    builder.button(text=t(lang, "gate.check"), callback_data="gate:check")
    builder.adjust(1)
    return builder.as_markup()


def credits_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "menu.redeem"), callback_data="menu:redeem")
    builder.adjust(1)
    return builder.as_markup()


CRYPTOBOT_URL = "https://t.me/CryptoBot"


def earnings_keyboard(lang: str = "en", *, state: str = "none") -> InlineKeyboardMarkup:
    """Earnings dashboard buttons.

    ``state`` is ``"ready"`` (Redeem Now), ``"locked"`` (Redeem Locked) or
    ``"none"`` (no redeem button). The CryptoBot setup link is always shown so
    the girl can start the bot before her first payout.
    """
    builder = InlineKeyboardBuilder()
    if state == "ready":
        builder.button(text=t(lang, "menu.redeem_now"), callback_data="redeem_now")
    elif state == "locked":
        builder.button(text=t(lang, "menu.redeem_locked"), callback_data="redeem_locked")
    builder.button(text=t(lang, "menu.setup_crypto"), url=CRYPTOBOT_URL)
    builder.adjust(1)
    return builder.as_markup()


def referral_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "btn.refresh"), callback_data="menu:referral")
    builder.button(text=t(lang, "menu.home"), callback_data="menu:home")
    builder.adjust(1)
    return builder.as_markup()


# ----------------------------------------------------------------- chat after end
def stay_online_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    """After adult chat ends: offer to stay online or go offline."""
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "session.stay_online"), callback_data="stay:online")
    builder.button(text=t(lang, "session.go_offline"), callback_data="stay:offline")
    builder.adjust(2)
    return builder.as_markup()


def idle_check_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    """Idle check: is the host still there?"""
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "session.idle_yes"), callback_data="idle:yes")
    builder.button(text=t(lang, "session.idle_no"), callback_data="idle:no")
    builder.adjust(2)
    return builder.as_markup()


def language_keyboard(counts: dict[str, int] | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        suffix = f" ({counts.get(code, 0)})" if counts is not None else ""
        builder.button(text=f"{label}{suffix}", callback_data=f"lang:{code}")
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


def tip_keyboard(lang: str = "en") -> InlineKeyboardMarkup:
    """Send a tip during an active adult chat."""
    builder = InlineKeyboardBuilder()
    builder.button(text=t(lang, "tip.send"), callback_data="tip:menu")
    builder.adjust(1)
    return builder.as_markup()


def tip_amount_keyboard() -> InlineKeyboardMarkup:
    """Pre-defined tip amounts + custom."""
    builder = InlineKeyboardBuilder()
    for amount in (10, 25, 50, 100):
        builder.button(text=f"💎 {amount}⭐", callback_data=f"tip:amount:{amount}")
    builder.button(text="✖️", callback_data="flow:cancel")
    builder.adjust(4, 1)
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
    builder.button(text="📢 Channel", callback_data="admin:chancheck")
    builder.button(text="🕓 Activity log", callback_data="admin:activity")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def admin_money() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💰 Payouts", callback_data="admin:payouts")
    builder.button(text="💳 Transactions", callback_data="admin:transactions")
    builder.button(text="🎟 Redeem codes", callback_data="adm:redeem")
    builder.button(text="💫 Refund fails", callback_data="admin:refunds")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def admin_users() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👤 User lookup", callback_data="admin:lookup")
    builder.button(text="👩 Girls", callback_data="adm:girls")
    builder.button(text="🎁 Referrals", callback_data="adm:referrals")
    builder.button(text="🚩 Reports", callback_data="admin:reports")
    builder.button(text="🚫 Ban user", callback_data="admin:ban")
    builder.button(text="✅ Unban user", callback_data="admin:unban")
    builder.button(text="📥 Download user info", callback_data="admin:export_users")
    builder.button(text="⬅️ Back", callback_data="admin:home")
    builder.adjust(2, 2, 2, 1, 1)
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
    builder.button(text="👩 Girls only", callback_data="bcseg:hosts")
    builder.button(text="👩 Girls online", callback_data="bcseg:girls_online")
    builder.button(text="👨 Guys only", callback_data="bcseg:guys")
    builder.button(text="✖️ Cancel", callback_data="flow:cancel")
    builder.adjust(2, 2, 2)
    return builder.as_markup()

