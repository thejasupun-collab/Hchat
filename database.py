"""Async SQLAlchemy engine and session management."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from models import Base

log = logging.getLogger(__name__)

# Columns added after the first release. ``create_all`` never alters existing
# tables, so these are applied with a tiny idempotent migration at startup.
EXTRA_COLUMNS: dict[str, dict[str, str]] = {
    "users": {
        "language_set_at": "TIMESTAMP",
        "idle_check_at": "TIMESTAMP",
        "price_stars": "INTEGER DEFAULT 0",
        "total_credits": "INTEGER DEFAULT 0",
        "first_earn_date": "TIMESTAMP",
        "last_payout_date": "TIMESTAMP",
    },
}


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
            await conn.run_sync(self._ensure_columns)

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

    @staticmethod
    def _ensure_columns(sync_conn) -> None:
        """Add the few columns introduced after the initial schema (idempotent)."""
        inspector = inspect(sync_conn)
        tables = set(inspector.get_table_names())
        for table, columns in EXTRA_COLUMNS.items():
            if table not in tables:
                continue
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name in existing:
                    continue
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"
                )
                log.info("Schema migrate: %s.%s added", table, name)

    async def dispose(self) -> None:
        await self._engine.dispose()
