"""Outbox guarantees: no event for a rolled-back change, exactly-once handling, dead letters."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.engine import get_sessionmaker
from app.core.db.ids import uuid7
from app.core.events import outbox
from app.core.events.handlers import on
from app.core.events.models import DeadLetter, OutboxEvent, ProcessedEvent

CALLS: list[dict[str, Any]] = []
FAILS: dict[str, int] = {}


@on("test.thing_happened")
async def record_call(session: AsyncSession, payload: dict[str, Any]) -> None:
    setting = (await session.execute(text("SELECT current_setting('app.org_id', true)"))).scalar()
    CALLS.append({**payload, "tenant": setting})


@on("test.always_fails", queue="messages")
async def always_fails(session: AsyncSession, payload: dict[str, Any]) -> None:
    raise RuntimeError("provider down")


class Sent(list[tuple[str, uuid.UUID, str]]):
    def __call__(self, handler: str, event_id: uuid.UUID, queue: str) -> None:
        self.append((handler, event_id, queue))


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    maker = get_sessionmaker()
    CALLS.clear()
    yield maker
    async with maker() as s, s.begin():
        for model in (ProcessedEvent, DeadLetter, OutboxEvent):
            await s.execute(delete(model))


async def _pending(maker: async_sessionmaker[AsyncSession]) -> int:
    async with maker() as s:
        return int(
            (
                await s.execute(
                    select(func.count())
                    .select_from(OutboxEvent)
                    .where(OutboxEvent.status == "pending")
                )
            ).scalar_one()
        )


async def test_rolled_back_change_emits_nothing(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as s:
        await s.begin()
        await outbox.emit(s, "test.thing_happened", {"n": 1}, org_id=uuid7())
        await s.rollback()
    assert await _pending(sessions) == 0
    sent = Sent()
    assert await outbox.dispatch_once(sessions, sent) == 0
    assert sent == []


async def test_committed_event_is_handled_exactly_once(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    org = uuid7()
    async with sessions() as s, s.begin():
        event = await outbox.emit(s, "test.thing_happened", {"n": 2}, org_id=org)
    sent = Sent()
    assert await outbox.dispatch_once(sessions, sent) == 1
    assert await outbox.dispatch_once(sessions, sent) == 0
    assert len(sent) == 1
    handler, event_id, queue = sent[0]
    assert (event_id, queue) == (event.id, "default")
    assert await outbox.process_event(sessions, handler, event_id) is True
    assert await outbox.process_event(sessions, handler, event_id) is False  # redelivery
    assert [{"n": 2, "tenant": str(org)}] == CALLS


async def test_two_dispatchers_never_double_send(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as s, s.begin():
        for i in range(60):
            await outbox.emit(s, "test.thing_happened", {"n": i}, org_id=uuid7())
    sent_a, sent_b = Sent(), Sent()
    await asyncio.gather(
        outbox.dispatch_once(sessions, sent_a, batch=25),
        outbox.dispatch_once(sessions, sent_b, batch=25),
    )
    while await outbox.dispatch_once(sessions, sent_a, batch=25):
        pass
    ids = [e for _, e, _ in sent_a + sent_b]
    assert len(ids) == 60
    assert len(set(ids)) == 60


async def test_failed_handler_lands_in_dead_letters_and_replays(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as s, s.begin():
        event = await outbox.emit(s, "test.always_fails", {}, org_id=uuid7())
    sent = Sent()
    await outbox.dispatch_once(sessions, sent)
    handler, event_id, queue = sent[0]
    assert queue == "messages"
    with pytest.raises(RuntimeError):
        await outbox.process_event(sessions, handler, event_id)
    # The failed attempt rolled back its processed marker, so a retry may run again.
    with pytest.raises(RuntimeError):
        await outbox.process_event(sessions, handler, event_id)
    await outbox.record_dead_letter(sessions, handler, event_id, "RuntimeError: provider down")
    async with sessions() as s:
        dl = (await s.execute(select(DeadLetter))).scalar_one()
        ev = await s.get(OutboxEvent, event.id)
    assert dl.org_id == event.org_id
    assert ev is not None
    assert ev.status == "failed"
    replay = Sent()
    assert await outbox.replay_dead_letters(sessions, replay) == 1
    assert replay == [(handler, event_id, "messages")]
    assert await outbox.replay_dead_letters(sessions, replay) == 0


def test_backoff_schedule() -> None:
    assert [outbox.next_retry_delay(i).total_seconds() for i in range(5)] == [  # type: ignore[union-attr]
        5,
        30,
        120,
        600,
        3600,
    ]
    assert outbox.next_retry_delay(5) is None


def test_celery_is_json_only_with_late_acks() -> None:
    from app.core.workers.celery_app import celery_app

    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert set(celery_app.conf.task_queues) == {"default", "messages", "documents", "finance"}
