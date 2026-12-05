"""Configuration loading for the Hchat Telegram bot.

Every secret lives in ``.env`` (gitignored, see ``.env.example``).
Nothing sensitive is hardcoded here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"

load_dotenv(ENV_FILE)


class ConfigError(RuntimeError):
    """Raised when .env is missing or holds invalid values."""


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_ids: frozenset[int]
    database_url: str
    redis_url: str
    log_level: str = "INFO"

    # ---------------------------------------------------------------- seeds
    # These only seed the ``bot_settings`` table on first boot. After that the
    # admin panel is the source of truth (see services/settings.py).
    adult_price_stars: int = 100
    session_minutes: int = 30
    accept_timeout_seconds: int = 60
    no_match_refund_seconds: int = 90
    earning_per_chat: int = 150
    min_rating_for_earning: int = 3
    payout_minimum: int = 1000
    broadcast_delay_ms: int = 50

    # ------------------------------------------------------- growth & access
    host_earning_percent: int = 75
    referral_reward_every: int = 20
    referral_reward_credits: int = 2
    referral_spend_target: int = 5000
    referral_spend_reward: int = 100
    auto_credit_on_no_match: int = 1
    force_join_enabled: int = 1
    required_channel: str = "@hiddenchatlk"
    redeem_enabled: int = 1
    log_chat_id: str = "-1005835547522"

    @property
    def primary_admin_id(self) -> int:
        """Lowest admin id — used as the default owner for reports."""
        return min(self.admin_ids)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def env_seeds() -> dict[str, Any]:
    """Seed values for the editable runtime settings (admin panel overrides)."""
    return {
        "adult_price_stars": _seed_int("ADULT_PRICE_STARS", 100),
        "session_minutes": _seed_int("SESSION_MINUTES", 30),
        "accept_timeout_seconds": _seed_int("ACCEPT_TIMEOUT_SECONDS", 60),
        "no_match_refund_seconds": _seed_int("NO_MATCH_REFUND_SECONDS", 90),
        "earning_per_chat": _seed_int("EARNING_PER_CHAT", 150),
        "min_rating_for_earning": _seed_int("MIN_RATING_FOR_EARNING", 3),
        "payout_minimum": _seed_int("PAYOUT_MINIMUM", 1000),
        "broadcast_delay_ms": _seed_int("BROADCAST_DELAY_MS", 50),
        "host_earning_percent": _seed_int("HOST_EARNING_PERCENT", 75),
        "referral_reward_every": _seed_int("REFERRAL_REWARD_EVERY", 20),
        "referral_reward_credits": _seed_int("REFERRAL_REWARD_CREDITS", 2),
        "referral_spend_target": _seed_int("REFERRAL_SPEND_TARGET", 5000),
        "referral_spend_reward": _seed_int("REFERRAL_SPEND_REWARD", 100),
        "auto_credit_on_no_match": _seed_int("AUTO_CREDIT_ON_NO_MATCH", 1),
        "force_join_enabled": _seed_int("FORCE_JOIN_ENABLED", 1),
        "required_channel": (
            os.getenv("REQUIRED_CHANNEL", "").strip() or "@hiddenchatlk"
        ),
        "redeem_enabled": _seed_int("REDEEM_ENABLED", 1),
        "log_chat_id": os.getenv("LOG_CHAT_ID", "").strip() or "-1005835547522",
    }


def _seed_int(name: str, default: int) -> int:
    return _env_int(name, default)



def _parse_admin_ids(raw: str) -> frozenset[int]:
    """Accept ``ADMIN_ID=123``, ``ADMIN_ID=123,456`` or ``ADMIN_IDS=123 456``."""
    admin_ids: set[int] = set()
    for chunk in raw.replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            admin_ids.add(int(chunk))
        except ValueError as exc:
            raise ConfigError(
                f"ADMIN_ID contains a non-numeric value: {chunk!r}. "
                "Use your numeric Telegram id (see @userinfobot)."
            ) from exc
    if not admin_ids:
        raise ConfigError("ADMIN_ID is empty — set it to your numeric Telegram user id.")
    return frozenset(admin_ids)


def load_settings() -> Settings:
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        raise ConfigError("BOT_TOKEN is missing. Copy .env.example to .env and fill it in.")
    prefix, _, secret = bot_token.partition(":")
    if not prefix.isdigit() or not secret:
        raise ConfigError("BOT_TOKEN is malformed; it must look like '<bot_id>:<secret>'.")

    raw_admin = os.getenv("ADMIN_ID") or os.getenv("ADMIN_IDS") or ""
    admin_ids = _parse_admin_ids(raw_admin)

    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        db_file = BASE_DIR / "data" / "hchat.sqlite3"
        db_file.parent.mkdir(parents=True, exist_ok=True)
        database_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0").strip()
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

    return Settings(
        bot_token=bot_token,
        admin_ids=admin_ids,
        database_url=database_url,
        redis_url=redis_url,
        log_level=log_level,
        **env_seeds(),
    )



settings = load_settings()


# ------------------------------------------------------------------ crypto pay
# CryptoBot (Crypto Pay API) — automated USDT payouts for girls.
# The token comes from @CryptoBot → "Create App". Empty = crypto features off.
CRYPTO_PAY_TOKEN: str = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
# 100 credits == 1 USDT. Used for crypto invoices and girl payouts.
CREDITS_PER_USDT: int = _env_int("CREDITS_PER_USDT", 100) or 100
# Credits a girl earns for every successfully completed 18+ chat.
EARN_CREDITS_PER_CHAT: int = _env_int("EARN_CREDITS_PER_CHAT", 100)
# Days a girl must wait between payouts (cooldown).
PAYOUT_COOLDOWN_DAYS: int = _env_int("PAYOUT_COOLDOWN_DAYS", 10)


def is_admin(user_id: int | None) -> bool:
    """True when ``user_id`` belongs to a configured admin."""
    return user_id is not None and user_id in settings.admin_ids
