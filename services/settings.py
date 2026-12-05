"""Runtime settings — editable from the admin panel, persisted in the database.

Values are cached in memory; changing one writes ``bot_settings`` plus an audit
row and refreshes the cache, so no restart is needed.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import BotSetting, SettingAudit, utcnow

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SettingSpec:
    key: str
    kind: str  # "int" | "bool" | "choice" | "str"
    default: Any
    minimum: int = 0
    maximum: int = 0
    label: str = ""
    hint: str = ""
    choices: tuple[str, ...] = ()
    group: str = "chat"


GROUPS: dict[str, str] = {
    "chat": "🔥 Chat & sessions",
    "money": "💰 Money & earnings",
    "referral": "🎁 Referrals",
    "access": "🔐 Access & language",
    "ops": "🛠 Ops",
}

_CHANNEL_RE = re.compile(
    r"^(@[A-Za-z][A-Za-z0-9_]{3,31}"
    r"|https://t\.me/[A-Za-z][A-Za-z0-9_]{3,31}"
    r"|-?\d{5,20})$"
)


SPECS: dict[str, SettingSpec] = {
    "adult_price_stars": SettingSpec(
        "adult_price_stars", "int", 100, 1, 10000, "🔥 18+ price (Stars)",
        "අලුත් invoice වලට විතරයි බලපාන්නේ", group="chat",
    ),
    "session_minutes": SettingSpec(
        "session_minutes", "int", 30, 5, 240, "⏱ Session length (min)",
        "අලුත් session වලට විතරයි", group="chat",
    ),
    "accept_timeout_seconds": SettingSpec(
        "accept_timeout_seconds", "int", 60, 15, 600, "🔔 Accept timeout (sec)",
        "Girl කෙනෙක් accept නොකළොත් ඊළඟ අයට යනවා", group="chat",
    ),
    "no_match_refund_seconds": SettingSpec(
        "no_match_refund_seconds", "int", 90, 30, 600, "🔎 Max search window (sec)",
        "මේ කාලය ඇතුළත කෙනෙක් accept නොකළොත් credits ආපහු එකතු වෙනවා",
        group="chat",
    ),
    "normal_chat_enabled": SettingSpec(
        "normal_chat_enabled", "bool", True, label="💬 Normal chat",
        hint="on / off", group="chat",
    ),
    "maintenance_mode": SettingSpec(
        "maintenance_mode", "bool", False, label="🛠 Maintenance mode",
        hint="on කළොත් admin ට විතරයි", group="chat",
    ),
    "payout_minimum": SettingSpec(
        "payout_minimum", "int", 1000, 0, 100000, "🏦 Payout minimum",
        "Payout list එකට එන අවම ගණන", group="money",
    ),
    "host_earning_percent": SettingSpec(
        "host_earning_percent", "int", 75, 1, 100, "👩 Girl share (%)",
        "User ගෙවන ගණනෙන් girl ට ලැබෙන ප්‍රතිශතය (75 = 75%)", group="money",
    ),
    "earning_per_chat": SettingSpec(
        "earning_per_chat", "int", 150, 0, 10000, "💰 Fallback earning per chat",
        "Payment record එකක් නැති පැරණි chat වලට විතරයි", group="money",
    ),
    "min_rating_for_earning": SettingSpec(
        "min_rating_for_earning", "int", 3, 1, 5, "⭐ Min rating for earning",
        "මේ rating එකට අඩු නම් earning නෑ", group="money",
    ),
    "auto_credit_on_no_match": SettingSpec(
        "auto_credit_on_no_match", "bool", True, label="💫 Auto credit on no match",
        hint="on = කෙනෙක් accept නොකළොත් credits ආපහු balance එකට", group="money",
    ),
    "redeem_enabled": SettingSpec(
        "redeem_enabled", "bool", True, label="🎟 Redeem codes",
        hint="on / off", group="money",
    ),
    "referral_reward_every": SettingSpec(
        "referral_reward_every", "int", 20, 1, 1000, "🎁 Referrals per reward",
        "Referral කීයකට වරක් credits දෙනවද", group="referral",
    ),
    "referral_reward_credits": SettingSpec(
        "referral_reward_credits", "int", 2, 0, 1000, "🎁 Credits per milestone",
        "Milestone එකකට ලැබෙන credits", group="referral",
    ),
    "referral_spend_target": SettingSpec(
        "referral_spend_target", "int", 5000, 0, 1000000, "🎁 Referral spend target",
        "Referral ලා මුළුමනින් spend කළ යුතු ගණන", group="referral",
    ),
    "referral_spend_reward": SettingSpec(
        "referral_spend_reward", "int", 100, 0, 10000, "🎁 Spend reward credits",
        "Target එකට පස්සේ ලැබෙන credits", group="referral",
    ),
    "force_join_enabled": SettingSpec(
        "force_join_enabled", "bool", True, label="📢 Force channel join",
        hint="on = bot පාවිච්චි කරන්න කලින් channel join වෙන්න ඕන", group="access",
    ),
    "required_channel": SettingSpec(
        "required_channel", "str", "@hiddenchatlk", label="📢 Required channel",
        hint="@username — bot එක එහි admin විය යුතුයි", group="access",
    ),
    "default_ui_language": SettingSpec(
        "default_ui_language", "choice", "en", label="🌐 Default language",
        hint="අලුත් users ලාට (en / si)", choices=("en", "si"), group="access",
    ),
    "broadcast_delay_ms": SettingSpec(
        "broadcast_delay_ms", "int", 50, 20, 1000, "📢 Broadcast delay (ms)",
        "Flood limit එකට හසු නොවෙන්න", group="ops",
    ),
    "log_chat_id": SettingSpec(
        "log_chat_id", "str", "-1005835547522", label="📥 Chat log group",
        hint="සියලු chats/images මේ group එකට copy වෙනවා (-100… group id)",
        group="ops",
    ),
}


def keys_in_group(group: str) -> tuple[str, ...]:
    """Setting keys of one panel section, in declaration order."""
    return tuple(key for key in ORDER if SPECS[key].group == group)

ORDER: tuple[str, ...] = tuple(SPECS)


def _parse(spec: SettingSpec, raw: str) -> Any | None:
    text = (raw or "").strip().lower()
    if spec.kind == "bool":
        if text in {"1", "true", "yes", "on", "y"}:
            return True
        if text in {"0", "false", "no", "off", "n"}:
            return False
        return None
    if spec.kind == "choice":
        return text if text in spec.choices else None
    if spec.kind == "str":
        value = (raw or "").strip()
        return value if _CHANNEL_RE.match(value) else None
    try:
        value = int(text)
    except ValueError:
        return None
    if value < spec.minimum or value > spec.maximum:
        return None
    return value


def invalid_message(spec: SettingSpec) -> str:
    if spec.kind == "bool":
        return "❌ <code>on</code> හෝ <code>off</code> ලියන්න."
    if spec.kind == "choice":
        options = " / ".join(f"<code>{choice}</code>" for choice in spec.choices)
        return f"❌ මේවායින් එකක් ලියන්න: {options}"
    if spec.kind == "str":
        return "❌ <code>@channelusername</code> එකක් ලියන්න."
    return f"❌ {spec.minimum} ත් {spec.maximum} ත් අතර පූර්ණ සංඛ්‍යාවක් ලියන්න."


class SettingsRuntime:
    def __init__(self) -> None:
        self._values: dict[str, Any] = {k: s.default for k, s in SPECS.items()}

    # ------------------------------------------------------------------ reads
    def get_int(self, key: str) -> int:
        return int(self._values.get(key, SPECS[key].default))

    def get_bool(self, key: str) -> bool:
        return bool(self._values.get(key, SPECS[key].default))

    def get_str(self, key: str) -> str:
        return str(self._values.get(key, SPECS[key].default))

    def display(self, key: str) -> str:
        value = self._values.get(key)
        if isinstance(value, bool):
            return "on" if value else "off"
        return str(value)

    # ----------------------------------------------------------------- writes
    async def load(self, session: AsyncSession) -> None:
        rows = (await session.execute(select(BotSetting))).scalars().all()
        for row in rows:
            spec = SPECS.get(row.key)
            if spec is None:
                continue
            parsed = _parse(spec, row.value)
            if parsed is not None:
                self._values[spec.key] = parsed
        log.info("Runtime settings loaded: %s", self._values)

    async def seed(self, session: AsyncSession, seeds: dict[str, Any]) -> None:
        existing = set((await session.execute(select(BotSetting.key))).scalars().all())
        added = 0
        for key, value in seeds.items():
            if key in SPECS and key not in existing:
                session.add(BotSetting(key=key, value=str(value)))
                added += 1
        if added:
            await session.commit()
        await self.load(session)

    async def set_value(
        self, session: AsyncSession, key: str, raw: str, admin_id: int
    ) -> tuple[bool, str]:
        spec = SPECS.get(key)
        if spec is None:
            return False, "❌ Unknown setting."
        parsed = _parse(spec, raw)
        if parsed is None:
            return False, invalid_message(spec)

        row = await session.get(BotSetting, key)
        old = row.value if row is not None else str(spec.default)
        if row is None:
            session.add(BotSetting(key=key, value=str(parsed), updated_by=admin_id))
        else:
            row.value = str(parsed)
            row.updated_at = utcnow()
            row.updated_by = admin_id
        session.add(
            SettingAudit(key=key, old_value=old, new_value=str(parsed), admin_id=admin_id)
        )
        await session.commit()
        self._values[key] = parsed
        return True, f"✅ <b>{spec.label}</b>: {old} → {parsed}"

    async def reset(
        self, session: AsyncSession, key: str, admin_id: int
    ) -> tuple[bool, str]:
        spec = SPECS.get(key)
        if spec is None:
            return False, "❌ Unknown setting."
        return await self.set_value(session, key, str(spec.default), admin_id)

    async def recent_audits(
        self, session: AsyncSession, limit: int = 5
    ) -> list[SettingAudit]:
        stmt = select(SettingAudit).order_by(SettingAudit.id.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())


runtime = SettingsRuntime()

