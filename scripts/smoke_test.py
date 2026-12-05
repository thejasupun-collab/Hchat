"""Offline smoke test — no Telegram network calls, safe for CI.

Covers settings seeding/validation, user creation, host claim, adult session
lifecycle, rating + earnings ledger, credit refunds, admin queries and i18n.
Run with ``python scripts/smoke_test.py``.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB_FILE = os.path.join(tempfile.gettempdir(), "hchat_smoke.sqlite3")
os.environ.setdefault("BOT_TOKEN", "123456:SMOKE_TEST_TOKEN")
os.environ.setdefault("ADMIN_ID", "1")
os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{DB_FILE}")

from aiogram import Bot  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Message, User as TgUser  # noqa: E402
from sqlalchemy import select  # noqa: E402

from config import env_seeds  # noqa: E402
from database import Database  # noqa: E402
from handlers import rating  # noqa: E402
from models import (  # noqa: E402
    CHAT_ADULT,
    PAYMENT_PAID,
    PAYMENT_REFUNDED,
    ROLE_GIRL,
    STATUS_AVAILABLE,
    HostEarning,
    User,
)
from services import admin_ops, matching, payments, sessions  # noqa: E402
from services.i18n import t  # noqa: E402
from services.settings import runtime  # noqa: E402

ADMIN = 1
BOT: Bot | None = None


class FakeSession(BaseSession):
    """Pretends to be aiohttp: every API call returns a valid object."""

    async def close(self) -> None:
        return None

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name in {"SendMessage", "EditMessageText", "CopyMessage"}:
            return Message(
                message_id=1,
                date=datetime.now(timezone.utc),
                chat=Chat(id=getattr(method, "chat_id", 1) or 1, type="private"),
                text=getattr(method, "text", "") or "",
            )
        return True


def callback(data: str, from_id: int) -> CallbackQuery:
    event = CallbackQuery(
        id="1",
        from_user=TgUser(id=from_id, is_bot=False, first_name="T"),
        chat_instance="ci",
        data=data,
        message=Message(
            message_id=2,
            date=datetime.now(timezone.utc),
            chat=Chat(id=from_id, type="private"),
            text="panel",
        ),
    )
    if BOT is not None:
        event.as_(BOT)
        if event.message is not None:
            event.message.as_(BOT)
    return event


def check(label: str, condition: bool) -> None:
    print(f"{'PASS' if condition else 'FAIL'} · {label}")
    if not condition:
        raise SystemExit(1)


async def run() -> None:
    global BOT

    if os.path.exists(DB_FILE):
        os.remove(DB_FILE)

    db = Database(f"sqlite+aiosqlite:///{DB_FILE}")
    await db.create_all()
    bot = Bot(token="123456:SMOKE_TEST_TOKEN", session=FakeSession())
    BOT = bot

    async with db.session() as session:
        await runtime.seed(session, env_seeds())
    check("settings seeded", runtime.get_int("adult_price_stars") > 0)

    async with db.session() as session:
        ok, _ = await runtime.set_value(session, "adult_price_stars", "250", ADMIN)
    check("setting accepted", ok and runtime.get_int("adult_price_stars") == 250)

    async with db.session() as session:
        ok, _ = await runtime.set_value(session, "adult_price_stars", "abc", ADMIN)
    check("invalid setting rejected", not ok)

    async with db.session() as session:
        ok, _ = await runtime.set_value(session, "default_ui_language", "si", ADMIN)
    check(
        "choice setting accepted",
        ok and runtime.get_str("default_ui_language") == "si",
    )

    check("i18n en", "Chat" in t("en", "menu.adult"))
    check("i18n si", "18+" in t("si", "menu.adult"))
    check("i18n fallback", t("xx", "menu.help") == t("en", "menu.help"))

    async with db.session() as session:
        guy = User(telegram_id=500, full_name="Guy", credits=200, role="guy")
        host = User(
            telegram_id=600,
            full_name="Host",
            role=ROLE_GIRL,
            is_online=True,
            status=STATUS_AVAILABLE,
            language="en",
        )
        session.add_all([guy, host])
        await session.commit()
        guy_id = guy.id

    async with db.session() as session:
        claimed = await matching.claim_next_host(session, "en", set())
    check(
        "host claimed atomically",
        claimed is not None and claimed.status == "waiting_accept",
    )

    chat = await sessions.start_adult_chat(db, 500, 600, "en")
    check("adult session started", chat is not None and chat.expires_at is not None)

    async with db.session() as session:
        await rating.cb_rate(callback(f"rate:{chat.id}:5", 500), session, db, "si")
    async with db.session() as session:
        host_row = await matching.get_user(session, 600)
        ledger = list((await session.execute(select(HostEarning))).scalars().all())
    check(
        "rating created earning",
        host_row.total_earnings > 0 and len(ledger) == 1,
    )

    ended = await sessions.end_chat(db, chat.id, "stop")
    check("session ended", ended is not None and ended.is_active is False)

    async with db.session() as session:
        payment = await payments.record_payment(
            session,
            user_db_id=guy_id,
            payload=payments.build_payload(100),
            charge_id=None,
            stars=100,
            status=PAYMENT_PAID,
        )
        payment_id = payment.id

    result = await payments.settle_unmatched(bot, db, payment_id)
    async with db.session() as session:
        guy_row = await matching.get_user(session, 500)
    check(
        f"credit refund ({result})",
        result == PAYMENT_REFUNDED and guy_row.credits >= 100,
    )

    async with db.session() as session:
        snapshot = await admin_ops.dashboard(session)
        health = await admin_ops.health(session, "memory")
        found = await admin_ops.user_snapshot(session, "500")
    check("dashboard query", snapshot["total_users"] >= 2)
    check("health query", health["db_ok"] is True)
    check("user lookup", found is not None and found["user"].telegram_id == 500)

    await bot.session.close()
    await db.dispose()
    print("SMOKE_OK")


if __name__ == "__main__":
    asyncio.run(run())

