"""Remembers the last relayed message per user, so /report can forward it."""

from __future__ import annotations

from typing import Optional

_last: dict[int, tuple[int, int]] = {}


def remember(telegram_id: int, chat_id: int, message_id: int) -> None:
    _last[telegram_id] = (chat_id, message_id)


def get(telegram_id: int) -> Optional[tuple[int, int]]:
    return _last.get(telegram_id)


def forget(telegram_id: int) -> None:
    _last.pop(telegram_id, None)
