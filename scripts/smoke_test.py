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
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB_FILE = os.path.join(tempfile.gettempdir(), "hchat_smoke.sqlite3")
os.environ.setdefault("BOT_TOKEN", "123456:SMOKE_TEST_TOKEN")
os.environ.setdefault("ADMIN_ID", "1")
os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{DB_FILE}")

from aiogram import Bot  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Message, User as TgUser  # noqa: E402
from sqlalchemy import func, inspect, select  # noqa: E402

import config as config_mod  # noqa: E402
from config import env_seeds  # noqa: E402
from database import Database  # noqa: E402
from handlers import adult_chat  # noqa: E402
from handlers import chat as chat_handlers  # noqa: E402
from handlers import girl as girl_handlers  # noqa: E402
from handlers import rating  # noqa: E402
from middlewares.relay import RelayMiddleware  # noqa: E402
from models import (  # noqa: E402
    CHAT_ADULT,
    CHAT_NORMAL,
    PAYMENT_CONSUMED,
    PAYMENT_CREDITED,
    PAYMENT_PAID,
    PAYMENT_REFUNDED,
    ROLE_GIRL,
    STATUS_AVAILABLE,
    STATUS_OFFLINE,
    HostEarning,
    MatchQueue,
    Payment,
    User,
)
from services import (  # noqa: E402
    admin_ops,
    matching,
    payments,
    redeem,
    referrals,
    sessions,
    stats,
)
from services.i18n import t  # noqa: E402
from services.offers import offers as offer_registry  # noqa: E402
from services.settings import runtime  # noqa: E402

ADMIN = 1
BOT: Bot | None = None


class FakeSession(BaseSession):
    """Pretends to be aiohttp: every API call returns a valid object."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        # When True every SendMessage raises, mimicking a girl who blocked the
        # bot — used to prove the 18+ flow refunds instead of getting stuck.
        self.fail_send = False

    async def close(self) -> None:
        return None

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.calls.append((name, getattr(method, "chat_id", None)))
        if name == "SendMessage" and self.fail_send:
            from aiogram.exceptions import TelegramBadRequest  # noqa: E402

            raise TelegramBadRequest(method=method, message="Forbidden: bot blocked")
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


class _FakeState:
    """Minimal FSMContext stand-in for direct handler calls in this test."""

    async def clear(self) -> None:
        return None


async def run() -> None:
    global BOT

    if os.path.exists(DB_FILE):
        os.remove(DB_FILE)

    db = Database(f"sqlite+aiosqlite:///{DB_FILE}")
    await db.create_all()
    async with db._engine.connect() as conn:  # noqa: SLF001 - test introspection
        columns = await conn.run_sync(
            lambda sync: [col["name"] for col in inspect(sync).get_columns("users")]
        )
    check("language_set_at column migrated", "language_set_at" in columns)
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
        host_row.total_earnings > 0
        and len(ledger) == 1
        and ledger[0].amount == int(250 * 75 / 100),
    )

    ended = await sessions.end_chat(db, chat.id, "stop")
    check("session ended", ended is not None and ended.is_active is False)

    async with db.session() as session:
        host_row = await matching.get_user(session, 600)
    check(
        "ended 18+ chat credits the girl 100",
        host_row.total_credits == 100 and host_row.first_earn_date is not None,
    )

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
        f"no-match auto credit ({result})",
        result == PAYMENT_CREDITED and guy_row.credits >= 100,
    )

    # ------------------------------------------------- 75% earning from payment
    async with db.session() as session:
        paid = await payments.record_payment(
            session,
            user_db_id=guy_id,
            payload=payments.build_payload(100, "en"),
            charge_id=None,
            stars=100,
            status=PAYMENT_PAID,
            note="credits",
        )
        paid_id = paid.id
    chat2 = await sessions.start_adult_chat(db, 500, 600, "en", payment_id=paid_id)
    check("second adult session started", chat2 is not None)
    async with db.session() as session:
        await rating.cb_rate(callback(f"rate:{chat2.id}:5", 500), session, db, "en")
    async with db.session() as session:
        last = (
            await session.execute(select(HostEarning).order_by(HostEarning.id.desc()))
        ).scalars().first()
    check("girl earns 75% of spend", last is not None and last.amount == 75)
    await sessions.end_chat(db, chat2.id, "stop")

    async with db.session() as session:
        host_row = await matching.get_user(session, 600)
    check("second ended chat adds 100 more credits", host_row.total_credits == 200)

    # ------------------------------------------- automated CryptoBot payout
    # Put her past the cooldown so redeem_now is allowed.
    async with db.session() as session:
        host_row = await matching.get_user(session, 600)
        host_row.last_payout_date = datetime.now(timezone.utc) - timedelta(days=11)
        await session.commit()

    class _FakeCryptoPay:
        ok = False
        calls: list = []

        def __init__(self, token, network=None):
            self.token = token

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def close(self):
            return None

        async def transfer(self, **kwargs):
            type(self).calls.append(kwargs)
            if not type(self).ok:
                raise RuntimeError("crypto-api-down")
            return SimpleNamespace(status="completed", amount=kwargs["amount"])

    orig_client = girl_handlers.AioCryptoPay
    orig_token = config_mod.CRYPTO_PAY_TOKEN
    girl_handlers.AioCryptoPay = _FakeCryptoPay
    config_mod.CRYPTO_PAY_TOKEN = "test:crypto"
    try:
        _FakeCryptoPay.ok = False
        async with db.session() as session:
            await girl_handlers.cb_redeem_now(callback("redeem_now", 600), session, "en")
        async with db.session() as session:
            host_row = await matching.get_user(session, 600)
        check("failed payout keeps credits", host_row.total_credits == 200)

        _FakeCryptoPay.ok = True
        async with db.session() as session:
            await girl_handlers.cb_redeem_now(callback("redeem_now", 600), session, "en")
        async with db.session() as session:
            host_row = await matching.get_user(session, 600)
            still_pending = int(
                await session.scalar(
                    select(func.count(HostEarning.id)).where(
                        HostEarning.host_id == host_row.id,
                        HostEarning.status == "pending",
                    )
                )
                or 0
            )
        check(
            "successful payout deducts all credits",
            host_row.total_credits == 0 and host_row.last_payout_date is not None,
        )
        check("payout settles pending ledger", still_pending == 0)
        last_call = _FakeCryptoPay.calls[-1]
        check(
            "payout uses spend_id + comment (not description)",
            last_call.get("asset") == "USDT"
            and float(last_call.get("amount", 0)) == 2.0
            and "spend_id" in last_call
            and last_call.get("comment") == "Chat earnings"
            and "description" not in last_call,
        )
    finally:
        girl_handlers.AioCryptoPay = orig_client
        config_mod.CRYPTO_PAY_TOKEN = orig_token

    # ------------------------------------------------------------ payment payload
    new_payload = payments.build_payload(100, "si", 600)
    parsed_new = payments.parse_payload(new_payload)
    legacy_payload = "adult:100:0:deadbeef"
    parsed_old = payments.parse_payload(legacy_payload)
    check(
        "payload locks language",
        parsed_new is not None
        and parsed_new[0] == 100
        and parsed_new[1] == "si"
        and parsed_new[2] == 600,
    )
    check(
        "legacy payload still parses",
        parsed_old is not None and parsed_old[0] == 100 and parsed_old[1] == "en",
    )

    # ---------------------------------------------------------------- stats view
    # Ending a chat sends girls offline (the "Stay Online" feature), so bring
    # the host back online before asserting the entry-screen counters.
    async with db.session() as session:
        host_row = await matching.get_user(session, 600)
        host_row.is_online = True
        host_row.status = STATUS_AVAILABLE
        await session.commit()
    async with db.session() as session:
        snapshot = await stats.entry_snapshot(session, guy_row)
    check(
        "entry stats count girls",
        snapshot["online"] >= 1 and snapshot["by_language"].get("en", 0) >= 1,
    )

    # ------------------------------------------------ normal chat (free queue)
    # Two plain users: role "guy", is_online left at its default (False).
    # Normal chat must pair them anyway — is_online only tracks 18+ hosts.
    async with db.session() as session:
        alice = User(telegram_id=700, full_name="Alice", role="guy")
        bob = User(telegram_id=701, full_name="Bob", role="guy")
        session.add_all([alice, bob])
        await session.commit()
        alice_id, bob_id = alice.id, bob.id

    async with db.session() as session:
        alice = await matching.get_user(session, 700)
        first = await chat_handlers.start_normal_search(bot, session, db, alice, "en")
        again = await chat_handlers.start_normal_search(bot, session, db, alice, "en")
        queued = int(await session.scalar(select(func.count(MatchQueue.id))) or 0)
    check(
        "normal: lone waiter queued exactly once",
        first is False and again is False and queued == 1,
    )

    async with db.session() as session:
        bob = await matching.get_user(session, 701)
        matched = await chat_handlers.start_normal_search(bot, session, db, bob, "en")
        queued = int(await session.scalar(select(func.count(MatchQueue.id))) or 0)
        active = await matching.get_active_chat(session, bob_id)
        alice_chat = await matching.get_active_chat(session, alice_id)
    check(
        "normal: two users matched",
        matched is True
        and queued == 0
        and active is not None
        and active.is_active is True
        and active.chat_type == CHAT_NORMAL
        and {active.guy_id, active.girl_id} == {alice_id, bob_id},
    )
    check(
        "normal: both users see the same chat",
        active is not None and alice_chat is not None and alice_chat.id == active.id,
    )

    # Same thing again, but through the real "Normal Chat" button callback —
    # this is the exact flow two accounts use on the menu.
    async with db.session() as session:
        await chat_handlers.cb_normal_chat(
            callback("chat:normal", 702), session, _FakeState(), db, "en"
        )
    async with db.session() as session:
        await chat_handlers.cb_normal_chat(
            callback("chat:normal", 703), session, _FakeState(), db, "en"
        )
        carol = await matching.get_user(session, 702)
        dave = await matching.get_user(session, 703)
        queued = int(await session.scalar(select(func.count(MatchQueue.id))) or 0)
        button_chat = await matching.get_active_chat(session, carol.id)
        dave_chat = await matching.get_active_chat(session, dave.id)
    check(
        "normal: button tap connects two accounts",
        queued == 0
        and button_chat is not None
        and dave_chat is not None
        and button_chat.id == dave_chat.id
        and {button_chat.guy_id, button_chat.girl_id} == {carol.id, dave.id},
    )

    # ...and the matched pair can actually talk to each other.
    hello = Message(
        message_id=10,
        date=datetime.now(timezone.utc),
        chat=Chat(id=702, type="private"),
        from_user=TgUser(id=702, is_bot=False, first_name="Carol"),
        text="hi there",
    )
    hello.as_(bot)

    async def _noop_handler(event, data):  # pragma: no cover - placeholder
        return None

    async with db.session() as session:
        carol_row = await matching.get_user(session, 702)
        await RelayMiddleware()(
            _noop_handler,
            hello,
            {"session": session, "bot": bot, "user_row": carol_row},
        )
    check(
        "normal: message relayed to partner",
        ("CopyMessage", 703) in bot.session.calls,
    )
    check(
        "normal: message mirrored to log group",
        ("CopyMessage", -1005835547522) in bot.session.calls,
    )

    async with db.session() as session:
        snapshot = await admin_ops.dashboard(session)
        health = await admin_ops.health(session, "memory")
        found = await admin_ops.user_snapshot(session, "500")
    check("dashboard query", snapshot["total_users"] >= 2)
    check("health query", health["db_ok"] is True)
    check("user lookup", found is not None and found["user"].telegram_id == 500)

    async with db.session() as session:
        export_rows = await admin_ops.export_users(session)
    check(
        "user export rows",
        len(export_rows) >= 2
        and {"telegram_id", "status", "credits"} <= set(export_rows[0]),
    )
    check(
        "log group setting seeded",
        runtime.get_str("log_chat_id") == "-1005835547522",
    )

    # ------------------------------------------------------------------ referrals
    async with db.session() as session:
        referrer = User(telegram_id=800, full_name="Ref", role="guy")
        session.add(referrer)
        await session.commit()
        referrer_id = referrer.id

    for index in range(20):
        async with db.session() as session:
            invited = User(
                telegram_id=810 + index, full_name=f"Inv{index}", role="guy"
            )
            session.add(invited)
            await session.commit()
            await referrals.register(session, invited, 800)

    async with db.session() as session:
        ref_row = await matching.get_user(session, 800)
        invited_count = await referrals.referral_count(session, referrer_id)
        paid_rewards = await referrals.rewards_paid(session, referrer_id)
    check(
        "20 referrals -> 2 credits",
        invited_count == 20 and ref_row.credits == 2 and paid_rewards == 2,
    )

    async with db.session() as session:
        extra = User(telegram_id=899, full_name="Inv20", role="guy")
        session.add(extra)
        await session.commit()
        await referrals.register(session, extra, 800)
        ref_row = await matching.get_user(session, 800)
    check("21st referral does not pay again", ref_row.credits == 2)

    async with db.session() as session:
        spender = await matching.get_user(session, 810)
        for _ in range(50):
            session.add(
                Payment(
                    user_id=spender.id,
                    payload=payments.build_payload(100, "en"),
                    charge_id=None,
                    stars=100,
                    status=PAYMENT_CONSUMED,
                )
            )
        await session.commit()

    async with db.session() as session:
        spender = await matching.get_user(session, 810)
        referrer_row, reward = await referrals.on_spend(session, spender)
        ref_row = await matching.get_user(session, 800)
        spend = await referrals.referral_spend(session, referrer_id)
    check(
        "5000 referral spend -> 100 credits",
        referrer_row is not None
        and reward == 100
        and spend >= 5000
        and ref_row.credits == 102,
    )

    # --------------------------------------------------------------------- redeem
    async with db.session() as session:
        code = await redeem.create(
            session, credits=50, max_uses=2, days=0, admin_id=ADMIN
        )
        code_text = code.code

    async with db.session() as session:
        alice_row = await matching.get_user(session, 700)
        status_1, credits_1 = await redeem.redeem(session, alice_row, code_text)
    async with db.session() as session:
        alice_row = await matching.get_user(session, 700)
        status_2, _ = await redeem.redeem(session, alice_row, code_text)
    async with db.session() as session:
        bob_row = await matching.get_user(session, 701)
        status_3, _ = await redeem.redeem(session, bob_row, code_text)
    async with db.session() as session:
        carol_row = await matching.get_user(session, 702)
        status_4, _ = await redeem.redeem(session, carol_row, code_text)
        missing_status, _ = await redeem.redeem(session, carol_row, "HC-NOPE-NOPE")
    check(
        "redeem code flow",
        status_1 == redeem.STATUS_OK
        and credits_1 == 50
        and status_2 == redeem.STATUS_USED
        and status_3 == redeem.STATUS_OK
        and status_4 == redeem.STATUS_EXHAUSTED
        and missing_status == redeem.STATUS_NOT_FOUND,
    )

    # ---------------------------------------------------- 18+ broadcast matching
    # When a guy pays the offer goes to EVERY online, available girl at once and
    # the first Accept wins. The engine must ALWAYS refund on a failed delivery /
    # empty pool / timeout, and only start a chat when a girl accepts.
    async with db.session() as session:
        guy18 = User(telegram_id=900, full_name="Guy18", role="guy", credits=0)
        girl18 = User(
            telegram_id=901,
            full_name="Girl18",
            role=ROLE_GIRL,
            is_online=True,
            status=STATUS_AVAILABLE,
            language="en",
        )
        session.add_all([guy18, girl18])
        await session.commit()
        guy18_id = guy18.id

    async def _paid(amount: int) -> int:
        async with db.session() as session:
            row = await payments.record_payment(
                session,
                user_db_id=guy18_id,
                payload=payments.build_payload(amount, "en"),
                charge_id=None,
                stars=amount,
                status=PAYMENT_PAID,
            )
            return row.id

    async def _guy_credits() -> int:
        async with db.session() as session:
            row = await matching.get_user(session, 900)
            return row.credits

    async def _payment_status(pid: int) -> str:
        async with db.session() as session:
            row = await session.get(Payment, pid)
            return row.status

    # Only girl 901 may be offered for the checks below (girl 600 is still
    # online from earlier sections).
    async with db.session() as session:
        online_other = await matching.get_user(session, 600)
        if online_other is not None:
            online_other.is_online = False
            online_other.status = STATUS_OFFLINE
        await session.commit()

    # --- delivery fails (girl blocked the bot) -> refund + release
    fail_pid = await _paid(100)
    bot.session.fail_send = True
    try:
        await adult_chat._run_broadcast_search(
            bot, db, guy_telegram_id=900, language="en",
            payment_id=fail_pid, lang="en", price=100,
        )
    finally:
        bot.session.fail_send = False
    async with db.session() as session:
        girl_row = await matching.get_user(session, 901)
    check(
        "18+ send failure refunds the guy",
        await _guy_credits() == 100
        and await _payment_status(fail_pid) == PAYMENT_CREDITED,
    )
    check("18+ send failure releases the girl", girl_row.status == STATUS_AVAILABLE)

    # --- no girl available -> refund
    async with db.session() as session:
        girl_row = await matching.get_user(session, 901)
        girl_row.status = STATUS_OFFLINE
        await session.commit()
    no_pid = await _paid(100)
    await adult_chat._run_broadcast_search(
        bot, db, guy_telegram_id=900, language="en",
        payment_id=no_pid, lang="en", price=100,
    )
    check(
        "18+ no-girl refunds the guy",
        await _guy_credits() == 200 and await _payment_status(no_pid) == PAYMENT_CREDITED,
    )

    # --- nobody accepts within the window -> refund + release
    async with db.session() as session:
        girl_row = await matching.get_user(session, 901)
        girl_row.status = STATUS_AVAILABLE
        girl_row.is_online = True
        await session.commit()
    to_pid = await _paid(100)
    real_get_int = adult_chat.runtime.get_int
    adult_chat.runtime.get_int = (  # type: ignore[assignment]
        lambda key: 1 if key == "accept_timeout_seconds" else real_get_int(key)
    )
    try:
        await adult_chat._run_broadcast_search(
            bot, db, guy_telegram_id=900, language="en",
            payment_id=to_pid, lang="en", price=100,
        )
    finally:
        adult_chat.runtime.get_int = real_get_int  # type: ignore[assignment]
    async with db.session() as session:
        girl_row = await matching.get_user(session, 901)
    check(
        "18+ timeout refunds the guy",
        await _guy_credits() == 300 and await _payment_status(to_pid) == PAYMENT_CREDITED,
    )
    check("18+ timeout releases the girl", girl_row.status == STATUS_AVAILABLE)

    # --- the girl accepts -> a real chat starts (payment consumed)
    acc_pid = await _paid(100)
    task = asyncio.create_task(
        adult_chat._run_broadcast_search(
            bot, db, guy_telegram_id=900, language="en",
            payment_id=acc_pid, lang="en", price=100,
        )
    )
    token = None
    for _ in range(150):
        await asyncio.sleep(0.02)
        pending = [
            o for o in offer_registry._offers.values()
            if o.host_telegram_id == 901 and o.message_id is not None
        ]
        if pending:
            token = pending[0].token
            break
    check("18+ broadcast reached the girl", token is not None)
    # Drive the real callback path: the first Accept wins and deletes the rest.
    await adult_chat.cb_offer(callback(f"offer:accept:{token}", 901), db, "en")
    await asyncio.wait_for(task, timeout=5)
    async with db.session() as session:
        guy_row = await matching.get_user(session, 900)
        active = await matching.get_active_chat(session, guy_row.id)
    check(
        "18+ accept starts an adult chat",
        active is not None
        and active.chat_type == CHAT_ADULT
        and active.is_active is True
        and await _payment_status(acc_pid) == PAYMENT_CONSUMED,
    )

    await bot.session.close()
    await db.dispose()
    print("SMOKE_OK")


if __name__ == "__main__":
    asyncio.run(run())

