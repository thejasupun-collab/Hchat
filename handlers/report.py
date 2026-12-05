"""/report — forward the offending message and participants to the admins."""

from __future__ import annotations

import logging
from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from config import settings
from database import Database
from models import Report, User
from services import matching, relay_cache
from services.i18n import t
from services.notify import notify

log = logging.getLogger(__name__)
router = Router(name="report")


@router.message(Command("report"))
async def cmd_report(message: Message, session, db: Database, lang: str) -> None:
    user = await matching.get_user(session, message.from_user.id)
    if user is None:
        await message.answer(t(lang, "normal.need_start"))
        return

    chat = await matching.get_active_chat(session, user.id)
    if chat is None:
        await message.answer(t(lang, "report.need_chat"))
        return

    partner_db_id = chat.girl_id if chat.guy_id == user.id else chat.guy_id
    partner = await session.get(User, partner_db_id) if partner_db_id else None
    if partner is None:
        await message.answer(t(lang, "report.partner_unknown"))
        return

    reason = (message.text or "").partition(" ")[2].strip() or None
    report = Report(
        reporter_id=user.id,
        reported_id=partner.id,
        chat_id=chat.id,
        reason=reason,
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)

    await message.answer(t(lang, "report.sent", id=report.id))

    last = relay_cache.get(user.telegram_id)
    summary = t(
        "en",
        "report.admin",
        id=report.id,
        reporter=user.telegram_id,
        reported=partner.telegram_id,
        chat=chat.id,
        type=chat.chat_type,
        reason=escape(reason or t("en", "report.no_reason")),
    )
    for admin_id in settings.admin_ids:
        await notify(message.bot, admin_id, summary)
        if last is not None:
            try:
                await message.bot.copy_message(admin_id, last[0], last[1])
            except Exception:  # pragma: no cover - best effort evidence
                log.info("Could not copy reported message for admin %s", admin_id)
