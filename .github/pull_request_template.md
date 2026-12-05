## What does this PR change?

<!-- one or two sentences -->

## Type

- [ ] Bug fix
- [ ] New feature (user flow)
- [ ] New feature (admin panel)
- [ ] i18n / strings
- [ ] Docs / CI / deployment

## Checklist

- [ ] `python scripts/check_locales.py` passes (new keys added to **en + si**)
- [ ] `python scripts/check_callbacks.py` passes (no dead buttons)
- [ ] `python scripts/smoke_test.py` passes
- [ ] No secrets added (`.env`, tokens, ids)
- [ ] Admin actions write to `admin_actions`
- [ ] Stars/refund paths still store `telegram_payment_charge_id`
