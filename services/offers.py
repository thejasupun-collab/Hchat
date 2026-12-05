"""In-memory registry of pending host offers (Accept / Ignore).

Each offer carries an ``asyncio.Event`` so the matching coroutine can wait for
the host's decision with a timeout instead of polling the database.

A ``search_id`` links offers that belong to the same guy's search so they can
be cancelled together when one girl accepts.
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
    search_id: str = ""
    message_id: Optional[int] = None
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

    def create(
        self,
        guy_telegram_id: int,
        host_telegram_id: int,
        language: str,
        search_id: str = "",
    ) -> Offer:
        token = secrets.token_hex(8)
        offer = Offer(
            token=token,
            guy_telegram_id=guy_telegram_id,
            host_telegram_id=host_telegram_id,
            language=language,
            search_id=search_id,
        )
        self._offers[token] = offer
        return offer

    def get(self, token: str) -> Optional[Offer]:
        return self._offers.get(token)

    def drop(self, token: str) -> None:
        self._offers.pop(token, None)

    def get_by_search(self, search_id: str) -> list[Offer]:
        """Return all offers belonging to one search."""
        return [o for o in self._offers.values() if o.search_id == search_id]

    def count(self) -> int:
        return len(self._offers)


offers = OfferRegistry()
