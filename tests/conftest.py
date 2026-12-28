import os

TEST_DB = "classhive_test"
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault(
    "DATABASE_URL", f"postgresql+asyncpg://classhive_app:classhive_app@localhost:5432/{TEST_DB}"
)
os.environ.setdefault(
    "DATABASE_MIGRATION_URL",
    f"postgresql+psycopg://classhive_owner:classhive_owner@localhost:5432/{TEST_DB}",
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/14")
os.environ.setdefault("CELERY_BROKER_URL", "redis://localhost:6379/15")
os.environ.setdefault("CELERY_EAGER", "true")
os.environ.setdefault("ARGON2_TIME_COST", "1")
os.environ.setdefault("ARGON2_MEMORY_KIB", "8192")
os.environ.setdefault("ARGON2_PARALLELISM", "1")

from collections.abc import AsyncIterator  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db.engine import get_engine  # noqa: E402
from app.main import create_app  # noqa: E402


def alembic_config() -> Config:
    cfg = Config("alembic.ini")
    cfg.attributes["url"] = get_settings().database_migration_url
    return cfg


@pytest.fixture(scope="session", autouse=True)
def clean_redis() -> None:
    import redis

    redis.Redis.from_url(get_settings().redis_url).flushdb()


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
def app(migrated_database: None) -> FastAPI:
    return create_app()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def conn() -> AsyncIterator[AsyncConnection]:
    """A connection as the app role inside a transaction that is always rolled back."""
    async with get_engine().connect() as connection:
        trans = await connection.begin()
        try:
            yield connection
        finally:
            await trans.rollback()


@pytest.fixture
async def db(conn: AsyncConnection) -> AsyncIterator[AsyncSession]:
    session = AsyncSession(
        bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    try:
        yield session
    finally:
        await session.close()


@pytest.fixture(autouse=True)
def _fresh_fake_gateway() -> None:
    from app.modules.fees import gateway

    gateway.FAKE.orders.clear()
    gateway.FAKE.payments.clear()
    gateway.FAKE.refunds.clear()
