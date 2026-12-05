# Contributing

Thanks for taking a look at Hchat. Small, focused pull requests are easiest to
review.

## Local setup

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # add BOT_TOKEN + ADMIN_ID
python main.py
```

Redis is optional locally (the bot falls back to in-memory FSM storage).

## Before you push

Run the same checks CI runs:

```bash
python -m compileall -q .
python scripts/check_locales.py     # every locale has the same keys/placeholders/tags
python scripts/check_callbacks.py   # every keyboard button has a handler
python scripts/smoke_test.py        # offline DB/flows test (no network)
```

## Conventions

- **Never commit secrets.** `.env` is gitignored; keep it that way.
- All user-facing text goes through `services/i18n.py` (`t(lang, "key", **kwargs)`)
  and must be added to **both** `locales/en.json` and `locales/si.json`.
- Admin-only features live in `handlers/admin.py` (the router is already filtered
  to `ADMIN_ID`s) and must log through `services/admin_ops.log_action()`.
- Any new Star/invoice path must keep the price inside the payload and store
  `telegram_payment_charge_id` so refunds stay possible.
- Prefer small modules under `services/` over fat handlers.

## Reporting bugs

Use the issue templates. For anything security related, read `SECURITY.md`
instead of opening a public issue.
