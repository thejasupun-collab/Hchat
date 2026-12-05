"""Referral links plus the two rewards.

* every ``referral_reward_every`` (20) referrals -> ``referral_reward_credits`` (2)
* all referrals together spent ``referral_spend_target`` (5000) -> 100 once

Every payout is stored in ``referral_rewards`` so a milestone can never be paid
twice, even across restarts.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from aiogram import Bot
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import PAYMENT_CONSUMED, Payment, Referral, ReferralReward, User
from services.settings import runtime

log = logging.getLogger(__name__)

COUNT = "count"
SPEND = "spend"


# --------------------------------------------------------------------- links
def invite_link(username: Optional[str], telegram_id: int) -> str:
    handle = (username or "HchatBot").lstrip("@")
    return f"https://t.me/{handle}?start=ref_{telegram_id}"


async def bot_username(bot: Bot) -> Optional[str]:
    try:
        me = await bot.me()
    except Exception:  # pragma: no cover - offline tests
        return None
    return getattr(me, "username", None)


async def invite_link_for(bot: Bot, user: User) -> str:
    return invite_link(await bot_username(bot), user.telegram_id)


# -------------------------------------------------------------------- counts
async def referral_count(session: AsyncSession, referrer_id: int) -> int:
    stmt = select(func.count(Referral.id)).where(Referral.referrer_id == referrer_id)
    return int((await session.execute(stmt)).scalar() or 0)


async def referral_spend(session: AsyncSession, referrer_id: int) -> int:
    """Credits/Stars their referrals actually spent on chats."""
    stmt = (
        select(func.coalesce(func.sum(Payment.stars), 0))
        .select_from(Referral)
        .join(Payment, Payment.user_id == Referral.referred_id)
        .where(
            Referral.referrer_id == referrer_id,
            Payment.status == PAYMENT_CONSUMED,
        )
    )
    return int((await session.execute(stmt)).scalar() or 0)


async def rewards_paid(session: AsyncSession, referrer_id: int) -> int:
    stmt = select(func.coalesce(func.sum(ReferralReward.amount), 0)).where(
        ReferralReward.referrer_id == referrer_id
    )
    return int((await session.execute(stmt)).scalar() or 0)


# ------------------------------------------------------------------ rewarding
async def _award_count(session: AsyncSession, referrer: User) -> int:
    every = max(1, runtime.get_int("referral_reward_every"))
    per_slot = runtime.get_int("referral_reward_credits")
    if per_slot <= 0:
        return 0

    count = await referral_count(session, referrer.id)
    earned_slots = count // every
    given = int(
        await session.scalar(
            select(func.count(ReferralReward.id)).where(
                ReferralReward.referrer_id == referrer.id,
                ReferralReward.kind == COUNT,
            )
        )
        or 0
    )
    if earned_slots <= given:
        return 0

    total = (earned_slots - given) * per_slot
    for slot in range(given + 1, earned_slots + 1):
        session.add(
            ReferralReward(
                referrer_id=referrer.id,
                kind=COUNT,
                threshold=slot * every,
                amount=per_slot,
            )
        )
    referrer.credits += total
    await session.commit()
    log.info(
        "Referral reward: %s +%s credits (%s referrals)",
        referrer.telegram_id,
        total,
        count,
    )
    return total


async def register(
    session: AsyncSession, new_user: User, referrer_telegram_id: int
) -> tuple[Optional[User], int]:
    """Attach ``new_user`` to an inviter. Returns (referrer, credits awarded)."""
    if new_user is None or referrer_telegram_id == new_user.telegram_id:
        return None, 0

    referrer = await session.scalar(
        select(User).where(User.telegram_id == referrer_telegram_id)
    )
    if referrer is None or referrer.is_banned:
        return None, 0

    already = await session.scalar(
        select(Referral.id).where(Referral.referred_id == new_user.id)
    )
    if already is not None:
        return None, 0

    session.add(Referral(referrer_id=referrer.id, referred_id=new_user.id))
    await session.commit()

    amount = await _award_count(session, referrer)
    return referrer, amount


async def on_spend(session: AsyncSession, spender: User) -> tuple[Optional[User], int]:
    """Called when ``spender`` consumed a paid chat."""
    referral = await session.scalar(
        select(Referral).where(Referral.referred_id == spender.id)
    )
    if referral is None:
        return None, 0

    referrer = await session.get(User, referral.referrer_id)
    if referrer is None:
        return None, 0

    target = runtime.get_int("referral_spend_target")
    reward = runtime.get_int("referral_spend_reward")
    if target <= 0 or reward <= 0:
        return None, 0

    if await referral_spend(session, referrer.id) < target:
        return None, 0

    already = await session.scalar(
        select(ReferralReward.id).where(
            ReferralReward.referrer_id == referrer.id,
            ReferralReward.kind == SPEND,
            ReferralReward.threshold == target,
        )
    )
    if already is not None:
        return None, 0

    session.add(
        ReferralReward(
            referrer_id=referrer.id, kind=SPEND, threshold=target, amount=reward
        )
    )
    referrer.credits += reward
    await session.commit()
    log.info(
        "Referral spend reward: %s +%s credits (target %s)",
        referrer.telegram_id,
        reward,
        target,
    )
    return referrer, reward


# ------------------------------------------------------------------ reporting
async def summary(session: AsyncSession, user: User) -> dict[str, Any]:
    every = max(1, runtime.get_int("referral_reward_every"))
    count = await referral_count(session, user.id)
    remainder = count % every
    return {
        "count": count,
        "spend": await referral_spend(session, user.id),
        "rewards": await rewards_paid(session, user.id),
        "every": every,
        "per_milestone": runtime.get_int("referral_reward_credits"),
        "next_in": every - remainder if remainder else every,
        "target": runtime.get_int("referral_spend_target"),
        "spend_reward": runtime.get_int("referral_spend_reward"),
    }


async def top_referrers(session: AsyncSession, limit: int = 10) -> list[dict[str, Any]]:
    stmt = (
        select(User.telegram_id, User.username, func.count(Referral.id))
        .join(Referral, Referral.referrer_id == User.id)
        .group_by(User.id)
        .order_by(func.count(Referral.id).desc())
        .limit(limit)
    )
    rows = []
    for telegram_id, username, total in (await session.execute(stmt)).all():
        rows.append(
            {
                "telegram_id": telegram_id,
                "username": username,
                "count": int(total or 0),
            }
        )
    return rows
