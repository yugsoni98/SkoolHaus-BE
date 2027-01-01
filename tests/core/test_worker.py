"""Celery wiring end to end, eager mode: dispatch -> handler -> retries -> dead letter."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.db.ids import uuid7
from app.core.events import outbox
from app.core.events.handlers import on
from app.core.events.models import DeadLetter, OutboxEvent, ProcessedEvent
from app.core.workers import celery_app as worker

SEEN: list[str] = []


@on("test.worker_ok")
async def ok_handler(session: AsyncSession, payload: dict[str, Any]) -> None:
    SEEN.append(payload["marker"])


@on("test.worker_fails")
async def failing_handler(session: AsyncSession, payload: dict[str, Any]) -> None:
    raise RuntimeError("still down")


def _run(fn: Any) -> Any:
    async def main() -> Any:
        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        try:
            return await fn(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(main())


@pytest.fixture
def clean() -> Iterator[None]:
    async def wipe(s: async_sessionmaker[AsyncSession]) -> None:
        async with s() as session, session.begin():
            for model in (ProcessedEvent, DeadLetter, OutboxEvent):
                await session.execute(delete(model))

    SEEN.clear()
    _run(wipe)
    yield
    _run(wipe)


@pytest.mark.usefixtures("clean")
def test_eager_dispatch_runs_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_load_handlers", lambda: None)

    async def make(s: async_sessionmaker[AsyncSession]) -> None:
        async with s() as session, session.begin():
            await outbox.emit(session, "test.worker_ok", {"marker": "m1"}, org_id=uuid7())

    _run(make)
    assert worker.dispatch_outbox.apply().get() == 1
    assert SEEN == ["m1"]


@pytest.mark.usefixtures("clean")
def test_exhausted_retries_write_dead_letter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_load_handlers", lambda: None)
    monkeypatch.setattr(outbox, "BACKOFF_SECONDS", ())  # no retries left: fail straight away

    async def make(s: async_sessionmaker[AsyncSession]) -> str:
        async with s() as session, session.begin():
            ev = await outbox.emit(session, "test.worker_fails", {}, org_id=uuid7())
        return str(ev.id)

    event_id = _run(make)
    handler = f"{failing_handler.__module__}:{failing_handler.__qualname__}"
    assert worker.run_handler.apply(args=[handler, event_id]).get() is False

    async def read(s: async_sessionmaker[AsyncSession]) -> list[DeadLetter]:
        async with s() as session:
            return list((await session.execute(select(DeadLetter))).scalars())

    letters = _run(read)
    assert len(letters) == 1
    assert "still down" in letters[0].error
    assert worker.replay_dead_letters.apply().get() == 1


def test_each_task_gets_a_redis_client_of_its_own_loop() -> None:
    """Every task runs in a fresh event loop. A shared Redis client made in the first task's
    loop failed in the next one ("Event loop is closed"), so permission checks, jobs and
    handlers failed in a real worker after its first task."""
    from app.core.redis import get_redis

    async def uses_redis(_sessions: Any) -> bool:
        return bool(await get_redis().ping())

    assert worker.run_async(uses_redis)
    assert worker.run_async(uses_redis)
    assert worker.run_async(uses_redis)
