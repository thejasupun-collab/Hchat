"""Runtime settings — editable from the admin panel, persisted in the database.

Values are cached in memory; changing one writes ``bot_settings`` plus an audit
row and refreshes the cache, so no restart is needed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import BotSetting, SettingAudit, utcnow

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SettingSpec:
    key: str
    kind: str  # "int" | "bool" | "choice"
    default: Any
    minimum: int = 0
    maximum: int = 0
    label: str = ""
    hint: str = ""
    choices: tuple[str, ...] = ()


SPECS: dict[str, SettingSpec] = {
    "adult_price_stars": SettingSpec(
        "adult_price_stars", "int", 100, 1, 10000, "🔥 18+ price (Stars)",
        "අලුත් invoice වලට විතරයි බලපාන්නේ",
    ),
    "session_minutes": SettingSpec(
        "session_minutes", "int", 30, 5, 240, "⏱ Session length (min)",
        "අලුත් session වලට විතරයි",
    ),
    "accept_timeout_seconds": SettingSpec(
        "accept_timeout_seconds", "int", 60, 15, 600, "🔔 Accept timeout (sec)",
        "Host එකෙක් accept නොකළොත් ඊළඟ අයට යනවා",
    ),
    "no_match_refund_seconds": SettingSpec(
        "no_match_refund_seconds", "int", 90, 30, 600, "💫 Refund delay (sec)",
        "Match නොවුණොත් refund trigger වෙන කාලය",
    ),
    "earning_per_chat": SettingSpec(
        "earning_per_chat", "int", 150, 0, 10000, "💰 Earning per chat",
        "Rating pass වුණාම host ට එකතු වෙන ගණන",
    ),
    "min_rating_for_earning": SettingSpec(
        "min_rating_for_earning", "int", 3, 1, 5, "⭐ Min rating for earning",
        "මේ rating එකට අඩු නම් earning නෑ",
    ),
    "payout_minimum": SettingSpec(
        "payout_minimum", "int", 1000, 0, 100000, "🏦 Payout minimum",
        "Payout list එකට එන අවම ගණන",
    ),
    "broadcast_delay_ms": SettingSpec(
        "broadcast_delay_ms", "int", 50, 20, 1000, "📢 Broadcast delay (ms)",
        "Flood limit එකට හසු නොවෙන්න",
    ),
    "normal_chat_enabled": SettingSpec(
        "normal_chat_enabled", "bool", True, label="💬 Normal chat", hint="on / off",
    ),
    "maintenance_mode": SettingSpec(
        "maintenance_mode", "bool", False, label="🛠 Maintenance mode",
        hint="on කළොත් admin ට විතරයි",
    ),
    "default_ui_language": SettingSpec(
        "default_ui_language", "choice", "en", label="🌐 Default language",
        hint="අලුත් users ලාට (en / si)", choices=("en", "si"),
    ),
}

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

    async def seed(self, session: AsyncSession, seeds: dict[str, int]) -> None:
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

