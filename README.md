# Hchat — Telegram anonymous chat bot

aiogram 3 bot with two-sided anonymous chat, a **runtime-editable admin panel**,
Telegram **Stars payments with automatic refunds**, host earning ledger and a
graceful, restart-safe session engine.

```
┌── users ────────────────┐        ┌── hosts (girl role) ──┐
│ 💬 Normal chat (free)   │        │ 🟢 Go online/offline  │
│ 🔥 18+ chat (Stars)     │ ─────► │ 🔔 Accept / Ignore    │
│ ⭐ rate + /report       │        │ 💰 earnings ledger    │
└─────────────────────────┘        └───────────────────────┘
                 ▲                              ▲
                 └──────── 🛠 admin panel ───────┘
                        (price, timers, payouts, refunds, bans)
```

## Features

- **18+ age gate** — Terms acceptance + DOB verification (`DD/MM/YYYY`); under 18 → permanent block + admin alert.
- **Normal chat** — free anonymous pairing with language preference, `/next`, `/stop`, message relay with `protect_content=True`.
- **18+ chat** — language → host availability → **100 ⭐ (configurable)** via Telegram Stars or in-bot credits → Accept/Ignore loop with per-host timeout → timed session → rating.
- **Refund-first payments** — if no host accepts, `refundStarPayment` runs automatically. Only if the refund call fails does the user see *“Try refund again / Keep as credit”* (never a silent conversion).
- **Earnings ledger** — `host_earnings(pending → paid)`, payouts approved in the panel; money moves off-platform.
- **Restart-safe** — `expires_at` in DB + 30 s sweeper, startup reconcile (closes stale chats, resets statuses, flags stuck payments).
- **Moderation** — `/report` forwards the offending message to admins, ban/unban, maintenance mode, throttled broadcast.

## Project structure

```
config.py             env loading + admin ids + seed defaults
models.py             SQLAlchemy 2.0 models (User, Chat, Payment, HostEarning, …)
database.py           async engine/session factory
middlewares.py        per-update DB session + ban/maintenance gate
keyboards.py          every inline keyboard
states.py             FSM state groups
main.py               wiring: storage, middlewares, routers, sweeper, shutdown
services/
  settings.py         runtime settings registry + validation + audit
  matching.py         queue, partner/host selection (atomic host claim)
  adult_flow.py       Accept/Ignore loop + refund on no-match
  sessions.py         start/end, expiry sweeper, startup reconcile
  payments.py         payloads, Stars invoices, refunds, credits
  offers.py           in-memory offer tokens
  tasks.py            background task registry (cancelled on shutdown)
  notify.py           safe send helpers
handlers/             start, normal_chat, adult_chat, chat_control,
                      rating, report, admin, relay
deploy/hchat.service  systemd unit (auto restart, SIGINT aware)
```

## Quick start (local)

```bash
cd Hchat
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env      # then fill BOT_TOKEN and ADMIN_ID
python main.py
```

Without Redis the bot logs a warning and falls back to `MemoryStorage`
(state is lost on restart — fine for testing, not for production).

## Environment variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `BOT_TOKEN` | ✅ | — | Token from @BotFather |
| `ADMIN_ID` | ✅ | — | Numeric admin id(s), comma-separated |
| `DATABASE_URL` | — | `sqlite+aiosqlite:///<abs>/data/hchat.sqlite3` | Any async SQLAlchemy URL (`postgresql+asyncpg://…`) |
| `REDIS_URL` | — | `redis://localhost:6379/0` | FSM storage |
| `LOG_LEVEL` | — | `INFO` | Logging level |
| `ADULT_PRICE_STARS` etc. | — | see `.env.example` | **Seed only** — afterwards the admin panel owns these values |

## Admin panel

`/admin` (also `/broadcast`, `/ban <id> [reason]`, `/unban <id>`):

| Button | What it does |
|---|---|
| 📊 Stats | users, bans, hosts online, active chats, pending earnings, refund pending, live price/timer |
| ⚙️ Settings | edit **price ⭐, session minutes, accept timeout, refund delay, earning per chat, min rating, payout minimum, broadcast delay, normal-chat on/off, maintenance mode** — applied instantly, no restart |
| 💰 Payouts | pending earnings grouped per host → “Pay” marks `pending → paid` (money offline) |
| 💫 Refund fails | stuck refunds → retry, or the user keeps the value as credit |
| 🚫 / ✅ Ban / Unban | also works for ids that never started the bot |
| 🚩 Reports | open reports + close-all |
| 📢 Broadcast | copy any message (text/photo/video) to every non-banned user with flood-safe delay |

Every settings change is validated (type + min/max) and written to
`settings_audit` (`key, old → new, admin_id`), visible under “🕓 Last changes”.
**Price lock:** the amount is embedded in the invoice payload
(`adult:<price>:<host_hint>:<nonce>`), so an invoice created before a price
change is still validated against the original amount.


## User flows

**Guy:** `/start` → Terms → role 👨 → 💬 Normal chat (free) or 🔥 18+ chat →
DOB gate → language → pay (credits or Stars invoice) → “🔎 searching…” →
host accepts → relaying with `protect_content` → `⏰ time up` / `/stop` →
⭐ rating → 🔄 “Chat again with her”.

**Host (👩):** `/start` → Terms → role 👩 → 🟢 Go online → 🔔 offer with
✅ Accept / ❌ Ignore (timeout = auto-ignore) → 30 min session → 💰 earnings →
admin approves payout. Going offline during a session ends it gracefully.

## Payment & refund rules

1. Payment is recorded with `telegram_payment_charge_id` — required for refunds.
2. **No host accepted** → automatic `refundStarPayment`.
3. Refund call fails (low Stars balance, window closed, …) → user chooses
   *retry refund* or *keep as credit*; admins get an alert and see the row in
   “Refund fails”. Nothing is converted without an explicit tap.
4. Paid from credits and no match → credits are always returned automatically.
5. Star prices are locked in the payload; `pre_checkout_query` rejects any
   mismatch.

## Rating & earnings

`rating ≥ min_rating_for_earning` → `earning_per_chat` is added to
`host_earnings(pending)` and `users.total_earnings`; below the threshold the
`trust_score` drops. `trust_score` only affects matching priority/moderation —
it never pays out.

## Deploy to a VPS (24/7, auto restart)

```bash
# 1. packages
sudo apt update && sudo apt install -y python3 python3-venv git redis-server
sudo systemctl enable --now redis-server

# 2. dedicated user + code
sudo useradd -m -d /opt/hchat hchat || true
sudo -u hchat git clone <your-repo> /opt/hchat
cd /opt/hchat
sudo -u hchat python3 -m venv venv
sudo -u hchat ./venv/bin/pip install -r requirements.txt

# 3. secrets (must be readable by the service user)
sudo -u hchat cp .env.example .env
sudo -u hchat nano .env          # BOT_TOKEN + ADMIN_ID
sudo chmod 600 /opt/hchat/.env

# 4. systemd
sudo cp deploy/hchat.service /etc/systemd/system/hchat.service
sudo systemctl daemon-reload
sudo systemctl enable --now hchat
systemctl status hchat --no-pager
journalctl -u hchat -f            # live logs
```

`deploy/hchat.service` uses `EnvironmentFile=/opt/hchat/.env`, `Restart=always`,
`KillSignal=SIGINT` and `TimeoutStopSec=30` so the `@dp.shutdown` hook cancels
background tasks and closes the DB pool cleanly.

**Update flow**

```bash
cd /opt/hchat && sudo -u hchat git pull
sudo -u hchat ./venv/bin/pip install -r requirements.txt
sudo systemctl restart hchat
```

**Backup (SQLite)**

```bash
sqlite3 /opt/hchat/data/hchat.sqlite3 ".backup '/root/hchat-$(date +%F).sqlite3'"
```

PostgreSQL: `DATABASE_URL=postgresql+asyncpg://hchat:secret@localhost:5432/hchat`
and use `pg_dump` instead.

## Test checklist (two Telegram accounts)

1. Guy `/start` → Terms → role → 💬 Normal chat from both accounts → messages relay both ways.
2. `/stop` → both notified → `/next` re-queues.
3. 🔥 18+ → DOB below 18 → instant block; above 18 → language → invoice.
4. Host offline → invoice paid → “searching…” → refund message (check `/admin → 💫 Refund fails` is empty).
5. Host online → Accept → 30 min session → `/stop` → ⭐ rating 4 → `/admin → 💰 Payouts` shows the earning.
6. `/admin → ⚙️ Settings` → change price to 250 → new invoice shows 250 ⭐ → old invoice still validates at its own price.
7. `systemctl restart hchat` mid-session → both sides get “server restart” and statuses reset.
8. `/report` → admin receives the forwarded message.

## Notes & limitations

- Age is **self-declared** (DOB + Terms); Telegram exposes no age verification API. Keep the Terms text, `/report` and bans in place — they are the actual safety net.
- `refundStarPayment` needs the bot's own Stars balance and works best soon after the charge, so refunds fire immediately.
- `protect_content` blocks forwarding/saving, not screenshots.
- In-memory offer tokens + sweeper assume a **single process** — keep `workers=1` (the systemd unit does).
- Rotate the token via @BotFather `/revoke` and update `.env` — nothing in the code changes.

## Language (Sinhala / English)

- UI strings live in `locales/en.json` and `locales/si.json` (113 keys each).
- `services/i18n.py` resolves: **user's stored `ui_language` → Telegram locale → panel default → English**.
- Users switch with `/language` or the 🌐 button in the main menu; the choice is stored in `users.ui_language`.
- `users.language` (si/en/id) stays dedicated to **host matching** — the two are independent on purpose.
- Telegram's command menu is localised too (`set_my_commands(..., language_code="si")`).
- Admin panel copy is still English/Sinhala mixed (it only ever goes to you).

Add a new language: create `locales/<code>.json`, add the code to `SUPPORTED` in `services/i18n.py`, then run:

```bash
python scripts/check_locales.py   # key parity + placeholder + HTML-tag check
```

## Admin toolkit (v2)

`/admin` is now a 4-section panel:

| Section | Contents |
|---|---|
| 📊 Overview | **Dashboard** (revenue 24h/7d, refunds, credited, matches, 18+ conversion, avg rating, pending earnings, open reports), **Health** (DB latency, FSM backend, uptime, background tasks, pending offers), **Activity log** (`admin_actions`) |
| 💰 Money | **Payouts** (approve → `pending` → `paid`), **Transactions** (last 12 payments with inline refund for `refund_pending`), **Refund fails** |
| 👥 Users | **User lookup** by id or `@username` (credits, earnings, chats, reports, spent stars, age check + buttons: ±100 credits, DM, ban/unban), **Reports**, Ban/Unban |
| 🛠 Ops | **Queue** (waiters + wait time, clear), **Broadcast** with segments (all / active 24h / hosts / guys), **Settings** |

- Every mutating admin action is written to `admin_actions` (`ban`, `unban`, `credits`, `payout`, `setting`, `broadcast`, `queue_clear`, `dm`) and shown under Activity.
- A **daily summary** (revenue, sessions, refunds, pending earnings, open reports) is sent to all admins at **09:00 server time**.
- New settings: `default_ui_language` (en/si). All previous settings stay live-editable.

## Quality checks (also run in CI)

```bash
python -m compileall -q .            # syntax
python scripts/check_locales.py      # en/si key parity, placeholders, HTML tags
python scripts/check_callbacks.py    # every keyboard button has a handler
python scripts/smoke_test.py         # offline DB/flows test, no Telegram calls
```

GitHub Actions (`.github/workflows/ci.yml`) runs the same four steps on Python
3.11 and 3.12 for every push and pull request.

## Repository layout extras

| Path | Purpose |
|---|---|
| `.github/workflows/ci.yml` | CI: compile, locale/callback guards, smoke test |
| `.github/ISSUE_TEMPLATE/` | bug report / feature request forms |
| `SECURITY.md` | token-leak and vulnerability reporting |
| `CONTRIBUTING.md` | local setup + conventions |
| `LICENSE` | MIT |

## License

MIT — see [LICENSE](LICENSE).



