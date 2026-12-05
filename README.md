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
- **18+ entry stats** — before anything is charged: 🟢 girls online, 💬 girls in chat, 🎟 your credits, price and session length.
- **18+ chat** — DOB gate → language (live counts per language) → **explicit pay choice** (100 ⭐ Stars or 100 🎟 credits) → **one random available girl** is offered (Accept/Ignore) with a 60 s window → timed session → rating. Any failure to reach her (no girl, send error, timeout or ignore) **refunds the credits automatically**, so a paid user is never stuck on "payment in progress".
- **Auto credit-back** — if no girl accepts, the full amount is added back to the user's profile balance (`auto_credit_on_no_match`, default on) and the payment is marked `credited`.
- **Girls earn 75%** of what the client actually paid for the chat (`host_earning_percent`), only when the rating meets the minimum.
- **Referrals** — deep links (`?start=ref_<id>`): every 20 referrals → 2 credits; when all referrals together spent 5000 → 100 credits once. Every payout is recorded in `referral_rewards`.
- **Redeem codes** — admin-created codes (credits, max uses, expiry) redeemed from 🎟 Credits; one use per user per code.
- **Forced channel join** — users must join `@hiddenchatlk` (configurable) before using the bot; the bot must be an admin there, otherwise the gate fails open and Health shows ❌.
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
  stats.py            live counters (girls online / in chat / per language)
  adult_flow.py       legacy broadcast engine (unused — see handlers/adult_chat.py)
  sessions.py         start/end, expiry sweeper, startup reconcile
  payments.py         payloads (price+language locked), Stars invoices, credits
  membership.py       cached forced-channel membership checks
  referrals.py        invite links + count / spend milestones
  redeem.py           promo codes
  offers.py           in-memory offer tokens
  tasks.py            background task registry (cancelled on shutdown)
  notify.py           safe send helpers
middlewares/          database/access, force_join (outer), relay (outer)
handlers/             start, girl, referral, redeem, gate, chat,
                      adult_chat, rating, report, admin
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
| `REQUIRED_CHANNEL` | — | `@hiddenchatlk` | Channel every user must join (bot must be admin) |
| `FORCE_JOIN_ENABLED` | — | `1` | Turn the channel gate on/off |
| `HOST_EARNING_PERCENT` | — | `75` | Girls' share of the client spend |
| `REFERRAL_*` | — | see `.env.example` | 20 referrals → 2 credits, 5000 spend → 100 |
| `LOG_LEVEL` | — | `INFO` | Logging level |
| `ADULT_PRICE_STARS` etc. | — | see `.env.example` | **Seed only** — afterwards the admin panel owns these values |

## Admin panel

`/admin` (also `/broadcast`, `/ban <id> [reason]`, `/unban <id>`):

| Button | What it does |
|---|---|
| 📊 Stats | users, bans, girls online / in chat / waiting, active chats, pending earnings, refunds, referral rewards, redeemed credits, live price/timer |
| ⚙️ Settings | grouped sections (Chat / Money / Referral / Access / Ops): **price ⭐, session minutes, accept timeout, max search window, girl share %, fallback earning, min rating, payout minimum, auto credit-back, redeem on/off, referral milestones, force join + channel, default language, broadcast delay, normal chat, maintenance** — applied instantly |
| 💰 Payouts | pending earnings grouped per girl → “Pay” marks `pending → paid` (money offline) |
| 💳 Transactions | last payments with Telegram id/@username, status filters, inline refund for `refund_pending` |
| 🎟 Redeem codes | create (`credits uses days`), list usage, deactivate |
| 💫 Refund fails | stuck refunds → retry, or the user keeps the value as credit |
| 👩 Girls | online list, force offline (ends the chat), set match language |
| 🎁 Referrals | top referrers, totals, rewards paid |
| 🚫 / ✅ Ban / Unban | also works for ids that never started the bot |
| 🚩 Reports | open reports + close-all |
| 📢 Broadcast | copy any message (text/photo/video) to every non-banned user with flood-safe delay and segments (all / active / girls / girls online / guys) |

Every settings change is validated (type + min/max) and written to
`settings_audit` (`key, old → new, admin_id`), visible under “🕓 Last changes”.
**Price lock:** the amount is embedded in the invoice payload
(`adult:<price>:<host_hint>:<nonce>`), so an invoice created before a price
change is still validated against the original amount.


## User flows

**Everyone is a user:** `/start` → Terms → “Chat only / Chat + earn” → 💬 Normal
chat (free) or 🔥 18+ chat. The menu also has 🎟 Credits (+ Redeem), 🎁 Referral,
🌐 Language and ❓ Help. Only girls additionally see **💰 Earn**.

**Guy / 18+:** 🔥 18+ chat → live stats (girls online / in chat / your credits) →
DOB gate → language (counts per language) → explicit **Pay credits** or
**Pay Stars** → “🔎 searching…” → girl accepts → relaying with
`protect_content` → `⏰ time up` / `/stop` → ⭐ rating → 🔄 “Chat again”.

**Girl:** 💰 Earn → **choose match language (mandatory)** → 🟢 Go online →
🔔 offer with ✅ Accept / ❌ Ignore (timeout = auto-ignore) → session →
**75% of what the client paid** → 💰 earnings → admin approves payout. Going
offline during a session ends it gracefully.

## Payment & refund rules

1. Payment is recorded with `telegram_payment_charge_id`; duplicate updates are
   ignored (one charge = one row).
2. **No girl accepted** → the amount is added back to `users.credits` and the
   payment becomes `credited` (`auto_credit_on_no_match`, default on).
   Credits-paid sessions always return to the balance.
3. Setting `auto_credit_on_no_match = off` restores refund-first: automatic
   `refundStarPayment`, and only if that fails the user chooses *retry refund*
   or *keep as credit* (visible under “Refund fails”).
4. The invoice payload locks **price and language**
   (`adult:<price>:<lang>:<host>:<nonce>`); `pre_checkout_query` rejects any
   amount mismatch, and legacy 4-part invoices still validate.
5. Paying while already in a chat → the amount is credited instead of searching.
6. `no_match_refund_seconds` is the **max search window**; when it expires the
   search settles instead of offering for ~12 minutes.

## Rating & earnings

`rating ≥ min_rating_for_earning` → the girl receives
**`host_earning_percent` (75%)** of what the user actually paid for that chat
(the `stars` of the consumed payment) → `host_earnings(pending)` and
`users.total_earnings`. `earning_per_chat` remains only as a fallback for legacy
chats without a payment row. Below the threshold the `trust_score` drops.
`trust_score` only affects matching priority/moderation — it never pays out.

## Referrals & redeem codes

| Feature | Rule |
|---|---|
| Invite link | `https://t.me/<bot>?start=ref_<telegram_id>` (shown in 🎁 Referral) |
| Count reward | every **20** referrals → **2 credits** (40 → +2 again) |
| Spend reward | all referrals together spent **5000** → **100 credits** once |
| Exactly-once | every payout is a `referral_rewards` row (`referrer, kind, threshold` unique) |
| Redeem | admin creates `HC-XXXX-XXXX` codes (credits, max uses, expiry); users redeem from 🎟 Credits → one use per user per code |
| Settings | `referral_reward_every`, `referral_reward_credits`, `referral_spend_target`, `referral_spend_reward`, `redeem_enabled` |

## Forced channel join

Every user (except admins) must be a member of `REQUIRED_CHANNEL`
(default `@hiddenchatlk`) before the bot answers. The check is
`getChatMember` with a 5-minute cache, the prompt has a **Join** URL button and
a **✅ I joined** re-check. Payment updates and the gate button itself always
pass through. If the bot is **not an admin** in the channel the check fails
open (nobody is blocked) and `/admin → 💚 Health` shows ❌ — fix the admin
rights in the channel to enforce it.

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
3. 🔥 18+ → entry stats (girls online / in chat / credits) → DOB below 18 → instant block; above 18 → language counts → **Pay** buttons.
4. Girl offline in that language → nothing charged; girl online → pay → “searching…” → Accept → session → `/stop` → ⭐ rating 4 → `/admin → 💰 Payouts` shows **75% of the paid amount**.
5. Girl online but ignores → after the search window the message says the amount was **added back to the profile balance**; check `/admin → 💳 Transactions` shows `credited`.
6. `/admin → ⚙️ Settings → 🔥 Chat` → change price to 250 → new invoice shows 250 ⭐ → old invoice still validates at its own price.
7. Girl taps 💰 Earn → language is required → 🟢 Go online → offers arrive only for that language.
8. User who is **not** in `@hiddenchatlk` → join prompt; after joining tap “✅ I joined” → onboarding continues. `/admin → 💚 Health` shows the bot is admin.
9. 🎁 Referral → copy the link → open it with a fresh account → referrer gets +2 credits at 20 referrals (check the DM).
10. 🎟 Credits → Redeem → admin-created code adds credits; the same user cannot reuse it.
11. `systemctl restart hchat` mid-session → both sides get “server restart” and statuses reset.
12. `/report` → admin receives the forwarded message.

## Notes & limitations

- Age is **self-declared** (DOB + Terms); Telegram exposes no age verification API. Keep the Terms text, `/report` and bans in place — they are the actual safety net.
- `refundStarPayment` needs the bot's own Stars balance and works best soon after the charge. With `auto_credit_on_no_match` on (default) the value is returned as **profile credits** instead, so the platform keeps the Stars.
- The forced-join gate needs the bot to be an **admin** in the channel; without that right `getChatMember` fails and the gate fails open (Health shows ❌).
- Referrals are counted per Telegram account; throwaway accounts are only limited by bans/reporting.
- New tables (`referrals`, `referral_rewards`, `redeem_codes`, `redeem_uses`) and the `users.language_set_at` column are created/migrated automatically at startup — no manual SQL needed.
- `protect_content` blocks forwarding/saving, not screenshots.
- In-memory offer tokens + sweeper assume a **single process** — keep `workers=1` (the systemd unit does).
- Rotate the token via @BotFather `/revoke` and update `.env` — nothing in the code changes.

## Language (Sinhala / English)

- UI strings live in `locales/en.json` and `locales/si.json` (148 keys each).
- `services/i18n.py` resolves: **user's stored `ui_language` → Telegram locale → panel default → English**.
- Users switch with `/language` or the 🌐 button in the main menu; the choice is stored in `users.ui_language`.
- `users.language` (si/en/id) stays dedicated to **chat matching** — girls pick it
  in 💰 Earn (`language_set_at` marks that they did) and clients pick it in the
  18+ flow; the UI language is independent on purpose.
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
| 📊 Overview | **Dashboard** (spend 24h split ⭐/🎟, girl share, girls online/in chat/waiting, refunds, credited, matches, 18+ conversion, avg rating, pending earnings, referral rewards, redeemed credits, open reports), **Health** (DB latency, FSM backend, uptime, tasks, offers, **channel admin check**), **Activity log** (`admin_actions`) |
| 💰 Money | **Payouts** (approve → `pending` → `paid`), **Transactions** (Telegram id/@username, status filters, inline refund), **Redeem codes** (create/list/deactivate), **Refund fails** |
| 👥 Users | **User lookup** by id or `@username` (credits, earnings, referral stats, chats, reports, spent stars, age check + buttons: ±100, set credits, DM, ban/unban), **Girls** (force offline, set language), **Referrals** (leaderboard), **Reports**, Ban/Unban |
| 🛠 Ops | **Queue** (waiters + wait time, clear), **Broadcast** with segments (all / active 24h / girls / girls online / guys), **Settings** grouped into Chat / Money / Referral / Access / Ops |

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



