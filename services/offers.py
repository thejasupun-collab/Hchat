"""In-memory registry of pending host offers (Accept / Ignore).

Each offer carries an ``asyncio.Event`` so the matching coroutine can wait for
the host's decision with a timeout instead of polling the database.
"""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Offer:
    token: str
    guy_telegram_id: int
    host_telegram_id: int
    language: str
    event: asyncio.Event = field(default_factory=asyncio.Event)
    accepted: bool = False
    decided: bool = False

    def decide(self, accepted: bool) -> bool:
        """Record the first decision only; returns True when it was applied."""
        if self.decided:
            return False
        self.decided = True
        self.accepted = accepted
        self.event.set()
        return True


class OfferRegistry:
    def __init__(self) -> None:
        self._offers: dict[str, Offer] = {}

    def create(self, guy_telegram_id: int, host_telegram_id: int, language: str) -> Offer:
        token = secrets.token_hex(8)
        offer = Offer(
            token=token,
            guy_telegram_id=guy_telegram_id,
            host_telegram_id=host_telegram_id,
            language=language,
        )
        self._offers[token] = offer
        return offer

    def get(self, token: str) -> Optional[Offer]:
        return self._offers.get(token)

    def drop(self, token: str) -> None:
        self._offers.pop(token, None)

    def count(self) -> int:
        return len(self._offers)


offers = OfferRegistry()
