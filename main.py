"""Hchat entry point: wire storage, middlewares, routers and run polling."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta

import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from config import env_seeds, settings
from database import Database
from handlers import (
    admin,
    adult_chat,
    chat,
    gate,
    girl,
    rating,
    redeem,
    referral,
    report,
    start,
)
from middlewares import AccessMiddleware, DatabaseMiddleware
from middlewares.force_join import ForceJoinMiddleware
from middlewares.relay import RelayMiddleware
from services import admin_ops, sessions, tasks
from services.notify import notify
from services.settings import runtime

log = logging.getLogger(__name__)

USER_COMMANDS = [
    BotCommand(command="start", description="Start / main menu"),
    BotCommand(command="help", description="How this bot works"),
    BotCommand(command="stop", description="End the current chat"),
    BotCommand(command="next", description="End chat and find a new partner"),
    BotCommand(command="report", description="Report your partner"),
    BotCommand(command="earn", description="Girls: go online and earn"),
    BotCommand(command="referral", description="Invite friends and earn credits"),
    BotCommand(command="redeem", description="Redeem a credit code"),
    BotCommand(command="cancel", description="Cancel searching / current step"),
    BotCommand(command="id", description="Show your Telegram ID"),
    BotCommand(command="ping", description="Check bot latency"),
    BotCommand(command="tip", description="Send a tip during 18+ chat"),
]

ADMIN_COMMANDS = USER_COMMANDS + [
    BotCommand(command="admin", description="Admin panel"),
    BotCommand(command="broadcast", description="Send a message to all users"),
    BotCommand(command="ban", description="Ban a user: /ban <id> [reason]"),
    BotCommand(command="unban", description="Unban a user: /unban <id>"),
]

# Localised command menu (Telegram shows this for Sinhala clients).
SI_COMMANDS = [
    BotCommand(command="start", description="පටන් ගන්න / main menu"),
    BotCommand(command="help", description="උදව්"),
    BotCommand(command="stop", description="chat එක අවසන් කරන්න"),
    BotCommand(command="next", description="අලුත් partner කෙනෙක් හොයන්න"),
    BotCommand(command="report", description="partner ව report කරන්න"),
    BotCommand(command="earn", description="ගැහැණු: online වෙලා earn කරන්න"),
    BotCommand(command="referral", description="යාළුවෝ invite කරලා credits ගන්න"),
    BotCommand(command="redeem", description="code එකක් redeem කරන්න"),
    BotCommand(command="cancel", description="අත්හරින්න"),
    BotCommand(command="language", description="භාෂාව වෙනස් කරන්න"),
    BotCommand(command="id", description="ඔයාගේ Telegram ID එක"),
    BotCommand(command="tip", description="💎 Tip එකක් දෙන්න (18+ chat වලදී)"),
]


def setup_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def daily_summary(bot: Bot, db: Database, hour: int = 9) -> None:
    """Send one KPI summary to the admins every day at ``hour`` (server local)."""
    while True:
        now = datetime.now()
        target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        await asyncio.sleep((target - now).total_seconds())

        try:
            async with db.session() as session:
                snapshot = await admin_ops.dashboard(session)
            text = (
                f"📅 <b>Daily summary</b> · {target:%d/%m/%Y}\n\n"
                f"👥 +{snapshot['new_users']} new · {snapshot['active_users']} active\n"
                f"🔥 {snapshot['adult_today']} sessions · "
                f"⭐ avg {snapshot['avg_rating']:.2f}\n"
                f"💫 Revenue 24h: <b>{snapshot['revenue_today']}</b> ⭐\n"
                f"💸 Refunds: {snapshot['refunds_today']} · "
                f"pending {snapshot['refund_pending']}\n"
                f"💰 Pending earnings: <b>{snapshot['pending_earnings']}</b> 🎟\n"
                f"🚩 Open reports: {snapshot['open_reports']}"
            )
            for admin_id in settings.admin_ids:
                await notify(bot, admin_id, text)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            log.exception("Daily summary failed")


async def build_storage() -> BaseStorage:
    """Redis-backed FSM when reachable, in-memory fallback for local dev."""
    try:
        client = aioredis.from_url(settings.redis_url)
        await client.ping()
        log.info("FSM storage: Redis (%s)", settings.redis_url)
        return RedisStorage(redis=client)
    except Exception as exc:
        log.warning("Redis unreachable (%s) — falling back to MemoryStorage", exc)
        return MemoryStorage()


async def build_app(*, with_background: bool = True):
    """Create bot + dispatcher. Kept separate so tests can build it offline."""
    db = Database(settings.database_url)
    await db.create_all()

    storage = await build_storage()
    admin_ops.set_storage_name(type(storage).__name__.replace("Storage", "") or "memory")
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=storage, db=db)

    # Outer middlewares run before any router filter.
    dp.update.outer_middleware(DatabaseMiddleware(db))
    dp.update.outer_middleware(AccessMiddleware())
    # Force-join first, then relay: relay must be OUTER so it catches every
    # message type (photo/video/voice/sticker), and it only runs when the
    # force-join gate let the update through.
    dp.message.outer_middleware(ForceJoinMiddleware())
    dp.message.outer_middleware(RelayMiddleware())
    dp.callback_query.outer_middleware(ForceJoinMiddleware())

    # Admin router first (filtered to admin ids); catch-all relay last.
    dp.include_routers(
        admin.router,
        gate.router,
        start.router,
        girl.router,
        referral.router,
        redeem.router,
        chat.router,
        adult_chat.router,
        rating.router,
        report.router,
    )

    async with db.session() as session:
        await runtime.seed(session, env_seeds())

    if with_background:
        await sessions.reconcile_on_startup(db, bot)
        tasks.spawn(sessions.sweeper(bot, db), name="session-sweeper")
        tasks.spawn(daily_summary(bot, db), name="daily-summary")

    async def on_shutdown() -> None:
        log.info("Graceful shutdown: cancelling background tasks…")
        await tasks.cancel_all()
        await db.dispose()

    dp.shutdown.register(on_shutdown)
    return bot, dp, db, storage


async def set_commands(bot: Bot) -> None:
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    with contextlib.suppress(TelegramAPIError):
        await bot.set_my_commands(
            SI_COMMANDS, scope=BotCommandScopeDefault(), language_code="si"
        )
    for admin_id in settings.admin_ids:
        with contextlib.suppress(TelegramAPIError):
            await bot.set_my_commands(
                ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id)
            )


async def main() -> None:
    setup_logging()
    bot, dp, _db, storage = await build_app()

    try:
        me = await bot.get_me()
    except TelegramUnauthorizedError:
        log.error(
            "Telegram rejected BOT_TOKEN (401 Unauthorized).\n"
            "Revoked or mistyped? Open @BotFather → /revoke, copy the new token "
            "into .env and restart."
        )
        with contextlib.suppress(Exception):
            await bot.session.close()
        raise SystemExit(2)

    log.info(
        "Bot @%s (%s) is up · admins=%s · price=%s⭐ · session=%s min",
        me.username,
        me.id,
        sorted(settings.admin_ids),
        runtime.get_int("adult_price_stars"),
        runtime.get_int("session_minutes"),
    )

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await set_commands(bot)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        with contextlib.suppress(Exception):
            await bot.session.close()
        with contextlib.suppress(Exception):
            await storage.close()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
