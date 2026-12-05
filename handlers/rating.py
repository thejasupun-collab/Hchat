"""Rating flow: hosts earn only when the rating meets the configured minimum."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy import func, select

from database import Database
from keyboards import chat_again_keyboard
from models import (
    CHAT_ADULT,
    PAYMENT_CONSUMED,
    Chat,
    HostEarning,
    Payment,
    User,
    utcnow,
)
from services.i18n import t
from services.notify import notify
from services.settings import runtime

log = logging.getLogger(__name__)
router = Router(name="rating")


@router.callback_query(F.data.startswith("rate:"))
async def cb_rate(callback: CallbackQuery, session, db: Database, lang: str) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return

    try:
        chat_id, stars = int(parts[1]), int(parts[2])
    except ValueError:
        await callback.answer(t(lang, "rating.bad"), show_alert=True)
        return
    if not 1 <= stars <= 5:
        await callback.answer(t(lang, "rating.bad"), show_alert=True)
        return

    chat = await session.get(Chat, chat_id)
    if chat is None or chat.chat_type != CHAT_ADULT:
        await callback.answer(t(lang, "rating.not_found"), show_alert=True)
        return
    if chat.rating is not None:
        await callback.answer(t(lang, "rating.already"), show_alert=True)
        return

    guy = await session.get(User, chat.guy_id)
    if guy is None or guy.telegram_id != callback.from_user.id:
        await callback.answer(t(lang, "rating.not_yours"), show_alert=True)
        return

    chat.rating = stars
    chat.rated_at = utcnow()

    host = await session.get(User, chat.girl_id) if chat.girl_id else None
    earning = 0
    if host is not None:
        minimum = runtime.get_int("min_rating_for_earning")
        percent = runtime.get_int("host_earning_percent")
        if stars >= minimum:
            # Girls get a share of what the user actually paid for this chat
            # (75% by default), not a fixed amount.
            spent = int(
                await session.scalar(
                    select(func.coalesce(func.sum(Payment.stars), 0)).where(
                        Payment.chat_id == chat.id,
                        Payment.status == PAYMENT_CONSUMED,
                    )
                )
                or 0
            )
            base = spent or runtime.get_int("adult_price_stars")
            earning = max(1, int(base * percent / 100)) if base > 0 else 0
            host.total_earnings += earning
            host.trust_score += 1
            session.add(
                HostEarning(
                    host_id=host.id,
                    chat_id=chat.id,
                    amount=earning,
                    rating=stars,
                    status="pending",
                )
            )
        else:
            host.trust_score = max(0, host.trust_score - 1)

    await session.commit()
    await callback.answer(t(lang, "rating.thanks", stars=stars))

    try:
        await callback.message.edit_text(t(lang, "rating.thanks", stars=stars))
    except Exception:  # pragma: no cover - message may already be edited
        pass

    if host is not None:
        if earning:
            await notify(
                callback.bot,
                host.telegram_id,
                t(host.ui_language, "rating.host_earned", amount=earning, stars=stars),
            )
        await callback.message.answer(
            t(lang, "rating.again"), reply_markup=chat_again_keyboard(host.telegram_id)
        )
