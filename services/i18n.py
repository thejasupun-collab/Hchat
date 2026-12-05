"""Tiny JSON-based i18n layer (no gettext, no extra dependencies).

Usage:
    from services.i18n import t
    await message.answer(t(lang, "normal.matched"))
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"
DEFAULT_LANG = "en"
SUPPORTED: tuple[str, ...] = ("en", "si")

log = logging.getLogger(__name__)
_cache: dict[str, dict[str, str]] = {}


def _load(lang: str) -> dict[str, str]:
    if lang in _cache:
        return _cache[lang]

    path = LOCALES_DIR / f"{lang}.json"
    data: dict[str, str] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.exception("Broken locale file: %s", path)
    else:  # pragma: no cover - misconfiguration
        log.warning("Locale file missing: %s", path)

    _cache[lang] = data
    return data


def normalize(lang: Optional[str]) -> str:
    """Accept ``si``, ``si-LK``, ``SI`` … and fall back to English."""
    if not lang:
        return DEFAULT_LANG
    code = lang.strip().lower().replace("_", "-").split("-")[0]
    return code if code in SUPPORTED else DEFAULT_LANG


def t(lang: Optional[str], key: str, **kwargs: Any) -> str:
    """Translate ``key`` for ``lang``; falls back to English then to the key."""
    code = normalize(lang)
    text = _load(code).get(key)
    if text is None:
        text = _load(DEFAULT_LANG).get(key)
    if text is None:
        log.warning("Missing i18n key %r (%s)", key, code)
        return key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError):
            log.warning("Bad placeholders in i18n key %r", key)
            return text
    return text


def language_name(lang: Optional[str]) -> str:
    return {"en": "English", "si": "සිංහල"}.get(normalize(lang), "English")


def reload() -> None:
    """Drop the cache (used by scripts/check_locales.py)."""
    _cache.clear()
