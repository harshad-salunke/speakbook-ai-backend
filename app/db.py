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


# Check constraints that changed after databases were already made. create_all never alters
# an existing constraint, so these are compared at startup and replaced when they differ.
# (table, name, expression). Keep each expression in step with models.py and schema.sql.
_CHECKS = [
    # Speaky took bubble slot 1, so the owner's 5 pins moved to 2-6 (was 1-5).
    ("skills", "skills_pinned_slot_check", "pinned_slot BETWEEN 1 AND 6"),
]


def check_matches(current: str, expected_expr: str) -> bool:
    """Is Postgres's text for a check (pg_get_constraintdef) the same rule as expected_expr?
    Postgres rewrites 'x BETWEEN 1 AND 6' as 'CHECK (((x >= 1) AND (x <= 6)))', so both sides
    are reduced to the same shape: BETWEEN expanded, brackets/spaces/case dropped."""
    import re

    def norm(s: str) -> str:
        s = re.sub(r"(\w+)\s+between\s+(\S+)\s+and\s+(\S+)", r"\1>=\2 and \1<=\3", s, flags=re.I)
        s = re.sub(r"^\s*check\b", "", s, flags=re.I)
        return re.sub(r"[\s()]", "", s).lower()

    return norm(current) == norm(expected_expr)


async def sync_checks(conn) -> list[str]:
    """Postgres only: replace each check in _CHECKS whose rule differs. Each one runs in its
    own savepoint, and a failure is logged rather than raised: the app must still start (the
    same SQL is in schema.sql to run by hand). Returns the names it replaced."""
    fixed: list[str] = []
    for table, name, expr in _CHECKS:
        try:
            async with conn.begin_nested():
                row = (await conn.execute(text(
                    "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
                    "WHERE c.conname = :n AND c.conrelid = to_regclass(:t)"), {"n": name, "t": table})).first()
                if row is not None and check_matches(row[0], expr):
                    continue
                await conn.execute(text(f'ALTER TABLE "{table}" DROP CONSTRAINT IF EXISTS "{name}"'))
                await conn.execute(text(f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" CHECK ({expr})'))
            fixed.append(name)
        except Exception:  # noqa: BLE001  (never block startup on this)
            log.warning("schema sync could not update check %s; run the ALTER in schema.sql", name, exc_info=True)
    return fixed


async def create_all() -> None:
    from app import models  # noqa: F401  (registers tables)

    fixed: list[str] = []
    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # Several workers start at once: one at a time creates tables and adds columns.
            await conn.execute(text("SELECT pg_advisory_xact_lock(7172021)"))
        await conn.run_sync(Base.metadata.create_all)
        added = await conn.run_sync(sync_columns)
        if conn.dialect.name == "postgresql":
            fixed = await sync_checks(conn)
    if added:
        log.info("schema sync added columns: %s", ", ".join(added))
    if fixed:
        log.info("schema sync updated check constraints: %s", ", ".join(fixed))
