"""Async database engine: Supabase Postgres (the only database, in dev and prod).

Adapted from the Kriya keyboard backend (pool sizing + cancellation-safe session close).
"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import anyio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

log = logging.getLogger("speakbook")
settings = get_settings()


class Base(DeclarativeBase):
    pass


def _database_url() -> str:
    """Supabase Postgres only. Accepts the URL as Supabase shows it (postgresql://...) and
    switches it to the asyncpg driver."""
    url = settings.database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set: use your Supabase session pooler connection string")
    if url.startswith("sqlite") and settings.app_env == "test":
        return url  # pytest harness only: a throwaway temp database, never dev or prod
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+asyncpg://" + url[len(prefix):]
    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError("DATABASE_URL must be a Supabase Postgres connection string")
    return url


DATABASE_URL = _database_url()

if DATABASE_URL.startswith("sqlite"):
    engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
else:
    connect_args = {}
    if ":6543/" in DATABASE_URL:
        # Transaction-mode pooler: named prepared statements break.
        connect_args["statement_cache_size"] = 0
    engine = create_async_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=30,
        pool_recycle=1800,
        connect_args=connect_args,
    )

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@asynccontextmanager
async def session_scope() -> AsyncGenerator[AsyncSession, None]:
    """A session whose close cannot be interrupted by request cancellation."""
    session = SessionLocal()
    try:
        yield session
    finally:
        with anyio.CancelScope(shield=True):
            try:
                await session.close()
            except Exception:
                log.warning("session close failed", exc_info=True)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with session_scope() as session:
        yield session


def sync_columns(conn) -> list[str]:
    """Additive schema sync (gap G9): add columns that exist in models.py but not yet in the
    database, so a deploy with a new column needs no manual ALTER TABLE. Only ADD COLUMN,
    nullable and without constraints; renames, drops and type changes stay manual. Returns
    the "table.column" names it added."""
    from sqlalchemy import inspect

    insp = inspect(conn)
    added: list[str] = []
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue  # create_all makes new tables
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have or col.primary_key:
                continue
            ddl_type = col.type.compile(dialect=conn.dialect)
            conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl_type}')
            added.append(f"{table.name}.{col.name}")
    return added


async def create_all() -> None:
    from app import models  # noqa: F401  (registers tables)

    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # Several workers start at once: one at a time creates tables and adds columns.
            await conn.execute(text("SELECT pg_advisory_xact_lock(7172021)"))
        await conn.run_sync(Base.metadata.create_all)
        added = await conn.run_sync(sync_columns)
    if added:
        log.info("schema sync added columns: %s", ", ".join(added))
