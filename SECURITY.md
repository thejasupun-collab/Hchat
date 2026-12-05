# Security policy

## Supported versions

Only the latest `main` commit is supported.

## Never commit secrets

- `BOT_TOKEN`, `ADMIN_ID` and `DATABASE_URL` belong in `.env` (gitignored).
- If a token leaks (chat, screenshot, log, commit), immediately revoke it with
  `@BotFather → /revoke` and put the new token in `.env` — the bot id stays the
  same, no code changes needed.
- If a token was ever committed, assume it is compromised: revoke it, then
  rewrite history (`git filter-repo`) before publishing the repo.

## Reporting a vulnerability

Open a **private** report through GitHub's *Security → Report a vulnerability*
tab, or message the maintainer directly. Please include:

- affected commit / version,
- reproduction steps,
- impact (money flow, data leak, privilege bypass, crash).

Do not open a public issue for exploitable problems.

## Built-in safeguards

- Admin commands are gated by `ADMIN_ID` at the router level (not inside handlers).
- Stars payments store `telegram_payment_charge_id`; failed matches are refunded
  automatically, and credits are only granted after an explicit user tap.
- Banned users and maintenance mode are enforced in `middlewares.py` before any
  handler runs.
- Every admin mutation is written to `admin_actions` for audit.
