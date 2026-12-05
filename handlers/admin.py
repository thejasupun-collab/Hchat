"""Admin panel: stats, runtime settings, payouts, refunds, bans, reports, broadcast."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select, update

from config import settings
from database import Database
from keyboards import (
    admin_money,
    admin_ops,
    admin_overview,
    admin_panel,
    admin_users,
    broadcast_confirm,
    broadcast_segments,
    cancel_keyboard,
)
from models import (
    PAYMENT_REFUND_PENDING,
    ROLE_GIRL,
    STATUS_OFFLINE,
    BroadcastRecord,
    Chat,
    HostEarning,
    Payment,
    Report,
    User,
    utcnow,
)
from services import admin_ops, matching
from services import payments as payments_service
from services.i18n import t
from services.notify import notify
from services.settings import ORDER, SPECS, runtime
from states import BanFlow, Broadcast, DirectMessage, LookupFlow, SettingEdit, UnbanFlow

log = logging.getLogger(__name__)
router = Router(name="admin")
router.message.filter(F.from_user.id.in_(list(settings.admin_ids)))
router.callback_query.filter(F.from_user.id.in_(list(settings.admin_ids)))


async def _reply(callback: CallbackQuery, text: str, **kwargs) -> None:
    if isinstance(callback.message, Message):
        await callback.message.answer(text, **kwargs)
    else:  # pragma: no cover - message can be inaccessible
        await callback.bot.send_message(callback.from_user.id, text, **kwargs)


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "🛠 <b>Hchat admin panel</b>\n\n"
        "📊 Overview — dashboard, health, activity log\n"
        "💰 Money — payouts, transactions, refund fails\n"
        "👥 Users — lookup, reports, ban/unban\n"
        "🛠 Ops — queue, broadcast, settings\n\n"
        "<i>Price / timers / earnings වෙනස් කරන්න: Ops → ⚙️ Settings</i>",
        reply_markup=admin_panel(),
    )


@router.callback_query(F.data == "admin:home")
async def cb_admin_home(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await _reply(callback, "🛠 <b>Admin panel</b>", reply_markup=admin_panel())


@router.callback_query(F.data == "adm:overview")
async def cb_adm_overview(callback: CallbackQuery) -> None:
    await callback.answer()
    await _reply(callback, "📊 <b>Overview</b>", reply_markup=admin_overview())


@router.callback_query(F.data == "adm:money")
async def cb_adm_money(callback: CallbackQuery) -> None:
    await callback.answer()
    await _reply(callback, "💰 <b>Money</b>", reply_markup=admin_money())


@router.callback_query(F.data == "adm:users")
async def cb_adm_users(callback: CallbackQuery) -> None:
    await callback.answer()
    await _reply(callback, "👥 <b>Users</b>", reply_markup=admin_users())


@router.callback_query(F.data == "adm:ops")
async def cb_adm_ops(callback: CallbackQuery) -> None:
    await callback.answer()
    await _reply(callback, "🛠 <b>Ops</b>", reply_markup=admin_ops())


@router.message(Command("cancel"))
async def cmd_admin_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("✖️ Cancelled.", reply_markup=admin_panel())


@router.callback_query(F.data == "admin:close")
async def cb_close(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    with contextlib.suppress(Exception):
        await callback.message.delete()


async def _dashboard_text(session) -> str:
    s = await admin_ops.dashboard(session)
    return (
        "📊 <b>Dashboard</b>\n\n"
        f"👥 Users: <b>{s['total_users']}</b> "
        f"(new 24h: {s['new_users']} · active 24h: {s['active_users']})\n"
        f"👩 Hosts online: <b>{s['hosts_online']}</b> · 🔎 Queued: <b>{s['queued']}</b>\n"
        f"💬 Active chats: <b>{s['active_chats']}</b>\n\n"
        f"💫 Revenue 24h: <b>{s['revenue_today']}</b> ⭐ · 7d: <b>{s['revenue_week']}</b> ⭐\n"
        f"💸 Refunds 24h: <b>{s['refunds_today']}</b> · "
        f"pending: <b>{s['refund_pending']}</b> · credited: <b>{s['credited_today']}</b>\n"
        f"💰 Pending earnings: <b>{s['pending_earnings']}</b> 🎟\n\n"
        f"🔥 18+ sessions 24h: <b>{s['adult_today']}</b> / {s['matches_today']} total "
        f"({s['conversion']:.0f}%)\n"
        f"⭐ Avg rating (7d): <b>{s['avg_rating']:.2f}</b>\n"
        f"🚩 Open reports: <b>{s['open_reports']}</b>\n\n"
        f"⚙️ Price: <b>{runtime.get_int('adult_price_stars')}</b> ⭐ · "
        f"Session: <b>{runtime.get_int('session_minutes')}</b> min\n"
        f"🛠 Maintenance: <b>{runtime.display('maintenance_mode')}</b>"
    )


@router.callback_query(F.data == "admin:stats")
async def cb_stats(callback: CallbackQuery, session) -> None:
    await callback.answer()
    await _reply(callback, await _dashboard_text(session), reply_markup=admin_overview())


@router.callback_query(F.data == "admin:health")
async def cb_health(callback: CallbackQuery, session) -> None:
    info = await admin_ops.health(session, admin_ops.storage_name())
    uptime = info["uptime_s"]
    hours, rest = divmod(uptime, 3600)
    minutes = rest // 60
    await callback.answer()
    await _reply(
        callback,
        "💚 <b>Health</b>\n\n"
        f"🗄 DB: {'✅' if info['db_ok'] else '❌'} <b>{info['db_ms']:.1f} ms</b>\n"
        f"🧠 FSM storage: <b>{info['storage']}</b>\n"
        f"⏱ Uptime: <b>{hours}h {minutes}m</b>\n"
        f"⚙️ Background tasks: <b>{info['background_tasks']}</b>\n"
        f"🔔 Pending offers: <b>{info['pending_offers']}</b>\n"
        f"💬 Active chats: <b>{info['active_chats']}</b> · "
        f"🔎 Queue: <b>{info['queued']}</b>",
        reply_markup=admin_overview(),
    )


@router.callback_query(F.data == "admin:activity")
async def cb_activity(callback: CallbackQuery, session) -> None:
    rows = await admin_ops.recent_actions(session, limit=12)
    await callback.answer()
    if not rows:
        await _reply(callback, "🕓 තවම admin action එකක් නෑ.", reply_markup=admin_overview())
        return

    lines = [
        f"• <code>{row.created_at:%d/%m %H:%M}</code> · <b>{row.action}</b>"
        f"{f' → <code>{row.target}</code>' if row.target else ''}"
        f"{f' · {escape(row.details or '')}' if row.details else ''}"
        for row in rows
    ]
    await _reply(
        callback,
        "🕓 <b>Activity log</b>\n\n" + "\n".join(lines),
        reply_markup=admin_overview(),
    )


@router.callback_query(F.data == "admin:transactions")
async def cb_transactions(callback: CallbackQuery, session) -> None:
    rows = await admin_ops.recent_payments(session, limit=12)
    await callback.answer()
    if not rows:
        await _reply(callback, "💳 තවම payment එකක් නෑ.", reply_markup=admin_money())
        return

    builder = InlineKeyboardBuilder()
    lines = []
    for payment in rows:
        lines.append(
            f"• #{payment.id} · {payment.stars}⭐ · <b>{payment.status}</b> · "
            f"user_id {payment.user_id}"
        )
        if payment.status == PAYMENT_REFUND_PENDING:
            builder.button(
                text=f"💫 Refund #{payment.id}", callback_data=f"admrefund:{payment.id}"
            )
    builder.button(text="⬅️ Back", callback_data="adm:money")
    builder.adjust(1)

    await _reply(
        callback,
        "💳 <b>Recent transactions</b>\n\n" + "\n".join(lines),
        reply_markup=builder.as_markup(),
    )


# ------------------------------------------------------------------ user lookup
@router.callback_query(F.data == "admin:lookup")
async def cb_lookup_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(LookupFlow.waiting_target)
    await callback.answer()
    await _reply(
        callback,
        "👤 <b>User lookup</b>\n\nTelegram ID එකක් හෝ <code>@username</code> එකක් ලියන්න.\n"
        "අත්හරින්න /cancel ඔබන්න.",
        reply_markup=cancel_keyboard(),
    )


@router.message(LookupFlow.waiting_target, F.text)
async def handle_lookup(message: Message, state: FSMContext, session) -> None:
    snapshot = await admin_ops.user_snapshot(session, message.text or "")
    if snapshot is None:
        await message.answer("❌ එහෙම user කෙනෙක් හම්බුණේ නෑ. නැවත ලියන්න හෝ /cancel.")
        return

    await state.clear()
    user: User = snapshot["user"]
    status = (
        "🚫 banned" if user.is_banned else ("🟢 online" if user.is_online else "⚪️ offline")
    )
    username = f" (@{escape(user.username)})" if user.username else ""
    text = (
        "👤 <b>User profile</b>\n\n"
        f"🆔 <code>{user.telegram_id}</code>{username}\n"
        f"👤 {escape(user.full_name or '—')} · role <b>{user.role}</b>\n"
        f"🌐 match: {user.language} · UI: {user.ui_language}\n"
        f"📌 {status} · status: <b>{user.status}</b>\n\n"
        f"🎟 Credits: <b>{user.credits}</b> · 💰 Total earned: <b>{user.total_earnings}</b>\n"
        f"💰 Pending payout: <b>{snapshot['pending_earnings']}</b> 🎟\n"
        f"⭐ Trust: <b>{user.trust_score}</b>\n"
        f"💬 Chats: <b>{snapshot['chats']}</b> · 🚩 Reports: <b>{snapshot['reports']}</b>\n"
        f"💫 Spent: <b>{snapshot['spent_stars']}</b> ⭐\n"
        f"🎂 Age verified: <b>{'yes' if user.age_confirmed_at else 'no'}</b> "
        f"({user.birth_year or '—'})\n"
        f"📅 Joined: <code>{user.created_at:%Y-%m-%d}</code>"
    )

    builder = InlineKeyboardBuilder()
    builder.button(text="🎟 +100", callback_data=f"admcred:{user.telegram_id}:100")
    builder.button(text="🎟 -100", callback_data=f"admcred:{user.telegram_id}:-100")
    builder.button(text="✉️ Message", callback_data=f"admmsg:{user.telegram_id}")
    if user.is_banned:
        builder.button(text="✅ Unban", callback_data=f"admunban:{user.telegram_id}")
    else:
        builder.button(text="🚫 Ban", callback_data=f"admban:{user.telegram_id}")
    builder.button(text="⬅️ Back", callback_data="adm:users")
    builder.adjust(2, 2, 1)

    await message.answer(text, reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("admcred:"))
async def cb_adm_credits(callback: CallbackQuery, session, bot: Bot) -> None:
    try:
        _, raw_tg, raw_delta = (callback.data or "").split(":")
        target_tg, delta = int(raw_tg), int(raw_delta)
    except ValueError:
        await callback.answer("❌ Invalid request", show_alert=True)
        return

    user = await matching.get_user(session, target_tg)
    if user is None:
        await callback.answer("❌ User not found", show_alert=True)
        return

    balance = await admin_ops.add_credits(session, user, delta)
    await admin_ops.log_action(
        session, callback.from_user.id, "credits", target_tg, f"{delta:+d} → {balance}"
    )
    await notify(
        bot,
        target_tg,
        t(
            user.ui_language,
            "credits.text",
            credits=balance,
            price=runtime.get_int("adult_price_stars"),
        ),
    )
    await callback.answer(f"🎟 {balance}")


@router.callback_query(F.data.startswith("admban:"))
async def cb_adm_ban_quick(callback: CallbackQuery, session, bot: Bot) -> None:
    target = int((callback.data or "").split(":")[-1])
    result = await _apply_ban(session, bot, target, "banned from admin panel")
    await admin_ops.log_action(session, callback.from_user.id, "ban", target, "panel")
    await callback.answer("🚫")
    await _reply(callback, result, reply_markup=admin_users())


@router.callback_query(F.data.startswith("admunban:"))
async def cb_adm_unban_quick(callback: CallbackQuery, session, bot: Bot) -> None:
    target = int((callback.data or "").split(":")[-1])
    result = await _apply_unban(session, bot, target)
    await admin_ops.log_action(session, callback.from_user.id, "unban", target, "panel")
    await callback.answer("✅")
    await _reply(callback, result, reply_markup=admin_users())


# ---------------------------------------------------------------------- queue
@router.callback_query(F.data == "admin:queue")
async def cb_queue(callback: CallbackQuery, session) -> None:
    rows = await admin_ops.queue_snapshot(session)
    await callback.answer()

    builder = InlineKeyboardBuilder()
    builder.button(text="🧹 Clear queue", callback_data="admq:clear")
    builder.button(text="⬅️ Back", callback_data="adm:ops")
    builder.adjust(1)
    markup = builder.as_markup()

    if not rows:
        await _reply(callback, "🔎 Queue එක හිස්.", reply_markup=markup)
        return

    lines = [
        f"• <code>{row['telegram_id']}</code> · {row['language']} · {row['wait_s']}s"
        for row in rows
    ]
    await _reply(
        callback, "🔎 <b>Match queue</b>\n\n" + "\n".join(lines), reply_markup=markup
    )


@router.callback_query(F.data.startswith("admq:clear"))
async def cb_queue_clear(callback: CallbackQuery, session) -> None:
    removed = await admin_ops.clear_queue(session)
    await admin_ops.log_action(
        session, callback.from_user.id, "queue_clear", None, f"{removed} rows"
    )
    await callback.answer(f"🧹 {removed}")
    await _reply(callback, f"🧹 Queue එකෙන් <b>{removed}</b> entries ඉවත් කළා.")


# -------------------------------------------------------------- direct message
@router.callback_query(F.data.startswith("admmsg:"))
async def cb_adm_dm(callback: CallbackQuery, state: FSMContext) -> None:
    target = int((callback.data or "").split(":")[-1])
    await state.set_state(DirectMessage.waiting_text)
    await state.update_data(dm_target=target)
    await callback.answer()
    await _reply(
        callback,
        f"✉️ <code>{target}</code> ට යවන්න ඕන message එක ලියන්න.\n"
        "අත්හරින්න /cancel ඔබන්න.",
        reply_markup=cancel_keyboard(),
    )


@router.message(DirectMessage.waiting_text, F.text)
async def handle_dm_send(
    message: Message, state: FSMContext, session, bot: Bot
) -> None:
    data = await state.get_data()
    target = data.get("dm_target")
    if not target:
        await state.clear()
        await message.answer("⚠️ Target එක නැති වුණා — /admin එකෙන් ආයෙ යන්න.")
        return

    await state.clear()
    delivered = await notify(bot, int(target), message.html_text)
    await admin_ops.log_action(
        session,
        message.from_user.id,
        "dm",
        target,
        "delivered" if delivered else "failed",
    )
    await message.answer(
        "✅ Message යැව්වා." if delivered else "⚠️ යවන්න බැරි වුණා (block කරලා ඇති)."
    )



# --------------------------------------------------------------------- settings
def _settings_menu():
    builder = InlineKeyboardBuilder()
    for key in ORDER:
        spec = SPECS[key]
        builder.button(
            text=f"{spec.label}: {runtime.display(key)}", callback_data=f"cfg:{key}"
        )
    builder.button(text="🕓 Last changes", callback_data="cfg:audit")
    builder.button(text="🌱 Reset all to defaults", callback_data="cfg:resetall")
    builder.adjust(1)
    return builder.as_markup()


@router.callback_query(F.data == "admin:settings")
async def cb_settings(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await _reply(
        callback,
        "⚙️ <b>Settings</b>\n\n"
        "Value එකක් වෙනස් කරන්න ඒක ඔබන්න. වෙනස්කම් එකපාරම live වෙනවා (restart ඕන නෑ).",
        reply_markup=_settings_menu(),
    )


@router.callback_query(F.data == "cfg:audit")
async def cb_cfg_audit(callback: CallbackQuery, session) -> None:
    rows = await runtime.recent_audits(session, limit=10)
    await callback.answer()
    if not rows:
        await _reply(callback, "🕓 තවම කිසිම වෙනසක් නෑ.")
        return
    lines = [
        f"• <b>{row.key}</b>: {row.old_value} → {row.new_value} "
        f"(<code>{row.admin_id}</code>)"
        for row in rows
    ]
    await _reply(callback, "🕓 <b>Last changes</b>\n\n" + "\n".join(lines))


@router.callback_query(F.data == "cfg:resetall")
async def cb_cfg_resetall(callback: CallbackQuery, session) -> None:
    for key in ORDER:
        await runtime.reset(session, key, callback.from_user.id)
    await callback.answer("🌱 Reset කළා")
    await _reply(
        callback,
        "🌱 හැම setting එකක්ම default එකට reset කළා.",
        reply_markup=_settings_menu(),
    )


@router.callback_query(F.data.startswith("cfgdef:"))
async def cb_cfg_default(callback: CallbackQuery, session) -> None:
    key = (callback.data or "").split(":", 1)[1]
    ok, message = await runtime.reset(session, key, callback.from_user.id)
    await callback.answer("↩️ Reset" if ok else "❌ Fail")
    await _reply(callback, message, reply_markup=_settings_menu())


@router.callback_query(F.data.startswith("cfg:"))
async def cb_cfg_item(callback: CallbackQuery, state: FSMContext) -> None:
    key = (callback.data or "").split(":", 1)[1]
    spec = SPECS.get(key)
    if spec is None:
        await callback.answer("❌ Unknown setting", show_alert=True)
        return

    await state.set_state(SettingEdit.waiting_value)
    await state.update_data(setting_key=key)
    await callback.answer()

    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ Default", callback_data=f"cfgdef:{key}")
    builder.button(text="✖️ Cancel", callback_data="admin:settings")
    builder.adjust(2)

    prompt = (
        "අලුත් අගය ලියන්න: <code>on</code> හෝ <code>off</code>"
        if spec.kind == "bool"
        else f"අලුත් අගය ලියන්න ({spec.minimum}–{spec.maximum}):"
    )
    await _reply(
        callback,
        f"{spec.label}\n\n"
        f"දැන්: <b>{runtime.display(key)}</b>\n"
        f"<i>{spec.hint}</i>\n\n{prompt}",
        reply_markup=builder.as_markup(),
    )


@router.message(SettingEdit.waiting_value, F.text)
async def handle_setting_value(message: Message, state: FSMContext, session) -> None:
    data = await state.get_data()
    key = data.get("setting_key")
    if not key:
        await state.clear()
        await message.answer("⚠️ Setting එක නැති වුණා — /admin එකෙන් ආයෙ යන්න.")
        return

    raw = (message.text or "").lstrip("/") if (message.text or "").startswith("/") else message.text
    ok, result = await runtime.set_value(session, key, raw or "", message.from_user.id)
    if not ok:
        await message.answer(f"{result}\n\nනැවත ලියන්න හෝ /cancel ඔබන්න.")
        return

    await admin_ops.log_action(
        session, message.from_user.id, "setting", key, (message.text or "")[:60]
    )
    await state.clear()
    await message.answer(result, reply_markup=_settings_menu())


# ---------------------------------------------------------------------- payouts
@router.callback_query(F.data == "admin:payouts")
async def cb_payouts(callback: CallbackQuery, session) -> None:
    rows = (
        await session.execute(
            select(User.telegram_id, func.sum(HostEarning.amount).label("total"))
            .join(HostEarning, HostEarning.host_id == User.id)
            .where(HostEarning.status == "pending")
            .group_by(User.telegram_id)
            .order_by(func.sum(HostEarning.amount).desc())
            .limit(20)
        )
    ).all()

    await callback.answer()
    if not rows:
        await _reply(callback, "💰 Pending payout එකක් නෑ.")
        return

    minimum = runtime.get_int("payout_minimum")
    builder = InlineKeyboardBuilder()
    lines = []
    for telegram_id, total in rows:
        amount = int(total or 0)
        marker = " · ⚠️ min එකට අඩු" if amount < minimum else ""
        lines.append(f"• <code>{telegram_id}</code> — <b>{amount}</b> 🎟{marker}")
        builder.button(
            text=f"✅ Pay {amount} → {telegram_id}", callback_data=f"payout:pay:{telegram_id}"
        )
    builder.adjust(1)

    await _reply(
        callback,
        f"💰 <b>Pending payouts</b> (minimum: {minimum} 🎟)\n\n" + "\n".join(lines),
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data.startswith("payout:pay:"))
async def cb_payout_pay(callback: CallbackQuery, session, bot: Bot) -> None:
    try:
        host_tg = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer("❌ වැරදි request", show_alert=True)
        return

    host = await matching.get_user(session, host_tg)
    if host is None:
        await callback.answer("❌ Host හම්බුණේ නෑ", show_alert=True)
        return

    entries = list(
        (
            await session.execute(
                select(HostEarning).where(
                    HostEarning.host_id == host.id, HostEarning.status == "pending"
                )
            )
        )
        .scalars()
        .all()
    )
    if not entries:
        await callback.answer("ℹ️ Pending earnings නෑ", show_alert=True)
        return

    total = sum(entry.amount for entry in entries)
    for entry in entries:
        entry.status = "paid"
        entry.paid_at = utcnow()
        entry.paid_by = callback.from_user.id
    await session.commit()
    await admin_ops.log_action(
        session, callback.from_user.id, "payout", host_tg, f"{total} credits"
    )

    await callback.answer("✅ Paid")
    await _reply(
        callback,
        f"✅ <code>{host_tg}</code> → <b>{total}</b> 🎟 paid විදිහට mark කළා.\n"
        "<i>සල්ලි මාරුව bot එකෙන් පිටත කරන්න.</i>",
    )
    await notify(bot, host_tg, f"🏦 Payout <b>{total} 🎟</b> approve වුණා. ස්තූතියි!")


# ----------------------------------------------------------------- refund fails
@router.callback_query(F.data == "admin:refunds")
async def cb_refunds(callback: CallbackQuery, session) -> None:
    rows = list(
        (
            await session.execute(
                select(Payment)
                .where(Payment.status == PAYMENT_REFUND_PENDING)
                .order_by(Payment.id.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    await callback.answer()
    if not rows:
        await _reply(callback, "💫 Refund pending එකක් නෑ — හැම දෙයක්ම settle.")
        return

    builder = InlineKeyboardBuilder()
    lines = []
    for payment in rows:
        lines.append(
            f"• #{payment.id} · user_id {payment.user_id} · {payment.stars}⭐ · "
            f"{escape(payment.note or '')}"
        )
        builder.button(text=f"💫 Refund #{payment.id}", callback_data=f"admrefund:{payment.id}")
    builder.adjust(1)

    await _reply(
        callback,
        "💫 <b>Refund pending</b>\n\n" + "\n".join(lines),
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data.startswith("admrefund:"))
async def cb_admin_refund(callback: CallbackQuery, db: Database) -> None:
    try:
        payment_id = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer("❌ වැරදි request", show_alert=True)
        return

    result = await payments_service.retry_refund(callback.bot, db, payment_id)
    if result == payments_service.PAYMENT_REFUNDED:
        await callback.answer("💫 Refunded")
        await _reply(callback, f"💫 Payment #{payment_id} refund කළා.")
    else:
        await callback.answer("⚠️ තවම refund කරන්න බෑ", show_alert=True)
        await _reply(callback, f"⚠️ Payment #{payment_id} refund fail — Stars balance එක බලන්න.")


# ------------------------------------------------------------------- ban/unban
async def _apply_ban(
    session, bot: Bot, telegram_id: int, reason: str | None
) -> str:
    if telegram_id in settings.admin_ids:
        return "❌ Admin කෙනෙක් ban කරන්න බෑ."

    user = await matching.get_user(session, telegram_id)
    if user is None:
        session.add(
            User(
                telegram_id=telegram_id,
                full_name="",
                is_banned=True,
                ban_reason=reason,
                status=STATUS_OFFLINE,
            )
        )
    else:
        user.is_banned = True
        user.ban_reason = reason
        user.is_online = False
        user.status = STATUS_OFFLINE
    await session.commit()

    await notify(bot, telegram_id, "🚫 ඔයාව මේ bot එකෙන් ban කරලා තියෙනවා.")
    suffix = f"\n📝 {escape(reason)}" if reason else ""
    return f"🚫 <code>{telegram_id}</code> ban කළා.{suffix}"


async def _apply_unban(session, bot: Bot, telegram_id: int) -> str:
    user = await matching.get_user(session, telegram_id)
    if user is None:
        return "❌ ඒ ID එකේ user කෙනෙක් නෑ."
    user.is_banned = False
    user.ban_reason = None
    await session.commit()
    await notify(bot, telegram_id, "✅ ඔයාගේ ban එක අයින් කළා. /start ඔබන්න.")
    return f"✅ <code>{telegram_id}</code> unbanned."


@router.message(Command("ban"))
async def cmd_ban(message: Message, command: CommandObject, session, bot: Bot) -> None:
    parts = (command.args or "").split(maxsplit=1)
    if not parts:
        await message.answer("Usage: <code>/ban &lt;telegram_id&gt; [reason]</code>")
        return
    try:
        target = int(parts[0])
    except ValueError:
        await message.answer("❌ ID එක සංඛ්‍යාවක් වෙන්න ඕන.")
        return
    reason = parts[1].strip() if len(parts) > 1 else None
    result = await _apply_ban(session, bot, target, reason)
    await admin_ops.log_action(session, message.from_user.id, "ban", target, reason or "-")
    await message.answer(result)


@router.message(Command("unban"))
async def cmd_unban(message: Message, command: CommandObject, session, bot: Bot) -> None:
    parts = (command.args or "").split(maxsplit=1)
    if not parts:
        await message.answer("Usage: <code>/unban &lt;telegram_id&gt;</code>")
        return
    try:
        target = int(parts[0])
    except ValueError:
        await message.answer("❌ ID එක සංඛ්‍යාවක් වෙන්න ඕන.")
        return
    result = await _apply_unban(session, bot, target)
    await admin_ops.log_action(session, message.from_user.id, "unban", target, "-")
    await message.answer(result)


@router.callback_query(F.data == "admin:ban")
async def cb_ban_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BanFlow.waiting_target)
    await callback.answer()
    await _reply(
        callback,
        "🚫 Ban කරන්න ඕන user ගේ <b>Telegram ID</b> එක ලියන්න.\n"
        "Reason එකත් දෙන්න පුළුවන්: <code>123456789 spam</code>",
        reply_markup=cancel_keyboard(),
    )


@router.message(BanFlow.waiting_target, F.text)
async def handle_ban_target(message: Message, state: FSMContext, session, bot: Bot) -> None:
    parts = (message.text or "").split(maxsplit=1)
    try:
        target = int(parts[0])
    except (ValueError, IndexError):
        await message.answer("❌ ID එක සංඛ්‍යාවක් වෙන්න ඕන. නැවත ලියන්න හෝ /cancel.")
        return
    reason = parts[1].strip() if len(parts) > 1 else None
    await state.clear()
    await message.answer(
        await _apply_ban(session, bot, target, reason), reply_markup=admin_panel()
    )


@router.callback_query(F.data == "admin:unban")
async def cb_unban_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(UnbanFlow.waiting_target)
    await callback.answer()
    await _reply(
        callback,
        "✅ Unban කරන්න ඕන user ගේ <b>Telegram ID</b> එක ලියන්න.",
        reply_markup=cancel_keyboard(),
    )


@router.message(UnbanFlow.waiting_target, F.text)
async def handle_unban_target(message: Message, state: FSMContext, session, bot: Bot) -> None:
    try:
        target = int((message.text or "").split()[0])
    except (ValueError, IndexError):
        await message.answer("❌ ID එක සංඛ්‍යාවක් වෙන්න ඕන. නැවත ලියන්න හෝ /cancel.")
        return
    await state.clear()
    await message.answer(
        await _apply_unban(session, bot, target), reply_markup=admin_panel()
    )


# ---------------------------------------------------------------------- reports
@router.callback_query(F.data == "admin:reports")
async def cb_reports(callback: CallbackQuery, session) -> None:
    rows = list(
        (
            await session.execute(
                select(Report)
                .where(Report.status == "open")
                .order_by(Report.id.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    await callback.answer()
    if not rows:
        await _reply(callback, "🚩 Open report එකක් නෑ.")
        return

    lines = [
        f"• #{report.id} · <code>{report.reporter_id}</code> → "
        f"<code>{report.reported_id}</code> · {escape(report.reason or '—')}"
        for report in rows
    ]
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ හැම report එකක්ම close කරන්න", callback_data="reports:clear")
    builder.adjust(1)

    await _reply(
        callback,
        "🚩 <b>Open reports</b>\n\n"
        + "\n".join(lines)
        + "\n\n<i>/ban &lt;telegram_id&gt; එකෙන් action ගන්න.</i>",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data == "reports:clear")
async def cb_reports_clear(callback: CallbackQuery, session) -> None:
    await session.execute(
        update(Report).where(Report.status == "open").values(status="closed")
    )
    await session.commit()
    await callback.answer("✅ Closed")
    await _reply(callback, "✅ හැම open report එකක්ම close කළා.")


# -------------------------------------------------------------------- broadcast
BROADCAST_PROMPT = (
    "📢 <b>Broadcast</b>\n\n"
    "හැම user ටම යවන්න ඕන message එක එවන්න — text, photo, video, document "
    "මොනවත් වුණත් එහෙමම copy වෙනවා.\n\n"
    "අත්හරින්න /cancel ඔබන්න."
)


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, state: FSMContext) -> None:
    await state.set_state(Broadcast.waiting_message)
    await message.answer(BROADCAST_PROMPT, reply_markup=cancel_keyboard())


@router.callback_query(F.data == "admin:broadcast")
async def cb_broadcast(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await _reply(
        callback,
        "📢 <b>Broadcast</b>\n\nකාට යවන්නද තෝරන්න:",
        reply_markup=broadcast_segments(),
    )


@router.callback_query(F.data.startswith("bcseg:"))
async def cb_broadcast_segment(
    callback: CallbackQuery, state: FSMContext, lang: str
) -> None:
    segment = (callback.data or "").split(":", 1)[-1]
    await state.set_state(Broadcast.waiting_message)
    await state.update_data(segment=segment)
    await callback.answer(f"👥 {segment}")
    await _reply(callback, BROADCAST_PROMPT, reply_markup=cancel_keyboard(lang))


@router.message(Broadcast.waiting_message)
async def broadcast_capture(message: Message, state: FSMContext) -> None:
    await state.update_data(
        src_chat_id=message.chat.id, src_message_id=message.message_id
    )
    await state.set_state(Broadcast.waiting_confirm)
    await message.answer(
        "👆 මේක තමයි යවන්නේ. හැමෝටම යවන්නද?",
        reply_markup=broadcast_confirm(),
    )


@router.callback_query(Broadcast.waiting_confirm, F.data == "broadcast:confirm")
async def broadcast_send(
    callback: CallbackQuery, state: FSMContext, session, bot: Bot, db: Database
) -> None:
    data = await state.get_data()
    await state.clear()

    src_chat_id = data.get("src_chat_id")
    src_message_id = data.get("src_message_id")
    if not src_chat_id or not src_message_id:
        await callback.answer("❌ Message එක නැති වුණා — ආයෙ උත්සාහ කරන්න.", show_alert=True)
        return

    await callback.answer("📤 යවනවා…")
    segment = data.get("segment", "all")
    recipients = await admin_ops.recipients(session, segment)
    if not recipients:
        await callback.message.answer("ℹ️ යවන්න user කෙනෙක් නෑ.")
        return

    status = await callback.message.answer(
        f"📤 <b>{len(recipients)}</b> users ({segment}) වෙත යවනවා…"
    )
    delay = runtime.get_int("broadcast_delay_ms") / 1000
    delivered = 0
    failed = 0

    for index, chat_id in enumerate(recipients, start=1):
        try:
            await bot.copy_message(
                chat_id=chat_id,
                from_chat_id=src_chat_id,
                message_id=src_message_id,
            )
            delivered += 1
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=src_chat_id,
                    message_id=src_message_id,
                )
                delivered += 1
            except TelegramAPIError:
                failed += 1
        except (TelegramForbiddenError, TelegramAPIError):
            failed += 1

        if index % 25 == 0:
            with contextlib.suppress(Exception):
                await status.edit_text(
                    f"📤 <b>{index}/{len(recipients)}</b> … "
                    f"✅ {delivered} · ❌ {failed}"
                )
        await asyncio.sleep(delay)

    session.add(
        BroadcastRecord(
            admin_id=callback.from_user.id,
            total=len(recipients),
            delivered=delivered,
            failed=failed,
        )
    )
    await session.commit()
    await admin_ops.log_action(
        session,
        callback.from_user.id,
        "broadcast",
        segment,
        f"{delivered}/{len(recipients)} delivered",
    )

    with contextlib.suppress(Exception):
        await status.edit_text(
            "📢 <b>Broadcast complete</b>\n\n"
            f"👥 Total: <b>{len(recipients)}</b>\n"
            f"✅ Delivered: <b>{delivered}</b>\n"
            f"❌ Failed: <b>{failed}</b>"
        )




