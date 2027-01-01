"""Write events in the same transaction as the change; dispatch them after commit."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import TenantContext, apply_tenant, maybe_tenant, tenant_scope
from app.core.events.handlers import handler_by_name, handlers_for
from app.core.events.models import DeadLetter, OutboxEvent, ProcessedEvent
from app.core.logging import get_logger
from app.core.telemetry import report_error

log = get_logger(__name__)

# Called with (handler_name, event_id, queue) to hand work to the queue.
Sender = Callable[[str, uuid.UUID, str], None]
BACKOFF_SECONDS = (5, 30, 120, 600, 3600)


async def emit(
    session: AsyncSession,
    name: str,
    payload: dict[str, Any] | None = None,
    *,
    org_id: uuid.UUID | None = None,
) -> OutboxEvent:
    """Record an event. Payloads hold ids and small facts, never names or phone numbers."""
    if org_id is None:
        ctx = maybe_tenant()
        org_id = ctx.org_id if ctx else None
    event = OutboxEvent(org_id=org_id, name=name, payload=payload or {})
    session.add(event)
    await session.flush()
    return event


async def dispatch_once(
    sessions: async_sessionmaker[AsyncSession], send: Sender, batch: int = 200
) -> int:
    """Claim pending events with SKIP LOCKED, send one task per handler, mark dispatched."""
    async with sessions() as session, session.begin():
        rows = (
            (
                await session.execute(
                    select(OutboxEvent)
                    .where(OutboxEvent.status == "pending")
                    .where(OutboxEvent.available_at <= text("now()"))
                    .order_by(OutboxEvent.available_at)
                    .limit(batch)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        for event in rows:
            for spec in handlers_for(event.name):
                send(spec.name, event.id, spec.queue)
            event.status = "dispatched"
            event.attempts = event.attempts + 1
        return len(rows)


async def process_event(
    sessions: async_sessionmaker[AsyncSession], handler_name: str, event_id: uuid.UUID
) -> bool:
    """Run one handler for one event under the event's tenant. False if it already ran."""
    spec = handler_by_name(handler_name)
    async with sessions() as session, session.begin():
        event = await session.get(OutboxEvent, event_id)
        if event is None:
            return False
        claimed = (
            await session.execute(
                insert(ProcessedEvent)
                .values(event_id=event_id, handler=handler_name)
                .on_conflict_do_nothing(index_elements=["event_id", "handler"])
                .returning(ProcessedEvent.id)
            )
        ).scalar_one_or_none()
        if claimed is None:
            return False
        if event.org_id is not None:
            await apply_tenant(session, event.org_id)
            with tenant_scope(TenantContext(org_id=event.org_id)):
                await spec.func(session, event.payload)
        else:
            await spec.func(session, event.payload)
        return True


async def record_dead_letter(
    sessions: async_sessionmaker[AsyncSession],
    handler_name: str,
    event_id: uuid.UUID | None,
    error: str,
) -> None:
    async with sessions() as session, session.begin():
        org_id = None
        if event_id is not None:
            event = await session.get(OutboxEvent, event_id)
            if event is not None:
                org_id = event.org_id
                event.status = "failed"
                event.last_error = error[:2000]
        session.add(
            DeadLetter(task=handler_name, event_id=event_id, org_id=org_id, error=error[:4000])
        )
    # An alert: an error in the log, and a Sentry event where Sentry is set up. The error
    # text stays in the table; it can hold names, so it is not sent.
    log.error(
        "dead_letter", task=handler_name, event_id=str(event_id) if event_id else None,
        org_id=str(org_id) if org_id else None,
    )  # fmt: skip
    report_error("A background job failed for good", task=handler_name)


async def replay_dead_letters(
    sessions: async_sessionmaker[AsyncSession], send: Sender, limit: int = 100
) -> int:
    async with sessions() as session, session.begin():
        rows = (
            (
                await session.execute(
                    select(DeadLetter)
                    .where(DeadLetter.replayed_at.is_(None))
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        for dl in rows:
            if dl.event_id is not None:
                spec = handler_by_name(dl.task)
                await session.execute(
                    update(OutboxEvent)
                    .where(OutboxEvent.id == dl.event_id)
                    .values(status="dispatched", last_error=None)
                )
                send(dl.task, dl.event_id, spec.queue)
            dl.replayed_at = datetime.now(UTC)
        return len(rows)


def next_retry_delay(retries: int) -> timedelta | None:
    if retries >= len(BACKOFF_SECONDS):
        return None
    return timedelta(seconds=BACKOFF_SECONDS[retries])
