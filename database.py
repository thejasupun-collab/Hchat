"""Async SQLAlchemy engine and session management."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from models import Base

log = logging.getLogger(__name__)


class Database:
    def __init__(self, url: str) -> None:
        self._url = url
        self._is_sqlite = url.startswith("sqlite")
        connect_args = {"timeout": 30} if self._is_sqlite else {}
        self._engine = create_async_engine(
            url,
            echo=False,
            future=True,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        self._session_factory = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )

    @property
    def is_sqlite(self) -> bool:
        return self._is_sqlite

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Per-call session; the caller commits when it is done."""
        async with self._session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def create_all(self) -> None:
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        if self._is_sqlite:
            try:
                async with self._engine.connect() as conn:
                    await conn.execution_options(isolation_level="AUTOCOMMIT")
                    await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
                    await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            except Exception:  # pragma: no cover - pragmas are best effort
                log.warning("Could not apply SQLite pragmas", exc_info=True)

        log.info(
            "Schema ready on %s",
            self._engine.url.render_as_string(hide_password=True),
        )

    async def dispose(self) -> None:
        await self._engine.dispose()
