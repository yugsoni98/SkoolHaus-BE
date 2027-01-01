"""One async engine per process and its session factory."""

from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.core.db import required as _required  # noqa: F401  (registers the flush guard)


@lru_cache
def get_engine() -> AsyncEngine:
    s = get_settings()
    return create_async_engine(
        s.database_url,
        pool_size=s.db_pool_size,
        max_overflow=s.db_max_overflow,
        pool_pre_ping=True,
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def check_database() -> None:
    from sqlalchemy import text

    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))


async def check_migrations_at_head() -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import text

    heads = set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())
    async with get_engine().connect() as conn:
        rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars()
        current = set(rows)
    if current != heads:
        raise RuntimeError("database migrations are not at head")
