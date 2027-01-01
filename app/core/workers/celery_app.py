"""Celery app: four queues, JSON only, late acks, retries with backoff, dead letters."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from celery import Celery
from celery.schedules import crontab
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.events import outbox
from app.core.events.handlers import QUEUES
from app.core.telemetry import init_sentry

settings = get_settings()
init_sentry(settings, "worker")

celery_app = Celery("skoolhaus", broker=settings.celery_broker_url)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_backend=None,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_default_queue="default",
    task_queues={q: {"exchange": q, "routing_key": q} for q in QUEUES},
    task_time_limit=300,
    task_soft_time_limit=240,
    timezone="UTC",
    enable_utc=True,
    task_always_eager=settings.celery_eager,
    beat_schedule={
        "dispatch-outbox": {"task": "core.dispatch_outbox", "schedule": 2.0},
        "audit-partitions": {"task": "audit.add_partitions", "schedule": 6 * 3600.0},
        "audit-verify": {"task": "audit.verify_chains", "schedule": 24 * 3600.0},
        "people-end-leavers": {"task": "people.end_leavers", "schedule": 3600.0},
        # 01:30 and 02:30 in India
        "fees-late-fees": {"task": "fees.late_fees", "schedule": crontab(hour=20, minute=0)},
        "fees-reconcile": {"task": "fees.reconcile", "schedule": crontab(hour=21, minute=0)},
        "comms-jobs": {"task": "comms.jobs", "schedule": 300.0},
        # 03:30 in India
        "jobs-clear-files": {
            "task": "core.clear_job_files",
            "schedule": crontab(hour=22, minute=0),
        },
        # 10:00 in India
        "comms-fee-reminders": {
            "task": "comms.fee_reminders",
            "schedule": crontab(hour=4, minute=30),
        },
    },
)


def run_async[T](fn: Callable[[async_sessionmaker[AsyncSession]], Awaitable[T]]) -> T:
    """Each task gets its own loop, a pool-less engine and a fresh Redis client, so no
    connection crosses loops."""
    from app.core.redis import close_redis, get_redis

    get_redis.cache_clear()  # one made in an earlier task's loop is dead in this one

    async def _main() -> T:
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            return await fn(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()
            await close_redis()

    return asyncio.run(_main())


# Background jobs a person started (a big student import, a year's report cards) run on the
# documents queue and may take longer than the few seconds other handlers need: stopping
# one at four minutes threw its work away and, taken again from the queue, it started over.
LONG_QUEUES = {"documents": (1500, 1800)}  # soft and hard limits, seconds


def send_to_queue(handler_name: str, event_id: uuid.UUID, queue: str) -> None:
    soft, hard = LONG_QUEUES.get(queue, (None, None))
    limits = {"soft_time_limit": soft, "time_limit": hard} if soft else {}
    run_handler.apply_async(args=[handler_name, str(event_id)], queue=queue, **limits)


def _collect_then_send(
    work: Callable[[async_sessionmaker[AsyncSession], outbox.Sender], Awaitable[int]],
) -> int:
    """Run the claim in its own loop, and only queue tasks after its transaction commits."""
    pending: list[tuple[str, uuid.UUID, str]] = []
    count = run_async(lambda s: work(s, lambda h, e, q: pending.append((h, e, q))))
    for handler_name, event_id, queue in pending:
        send_to_queue(handler_name, event_id, queue)
    return count


@celery_app.task(name="core.dispatch_outbox")  # type: ignore[untyped-decorator]
def dispatch_outbox() -> int:
    _load_handlers()
    return _collect_then_send(outbox.dispatch_once)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="core.run_handler", bind=True, max_retries=len(outbox.BACKOFF_SECONDS)
)
def run_handler(self: Any, handler_name: str, event_id: str) -> bool:
    _load_handlers()
    eid = uuid.UUID(event_id)
    try:
        return run_async(lambda s: outbox.process_event(s, handler_name, eid))
    except Exception as exc:
        delay = outbox.next_retry_delay(self.request.retries)
        if delay is None:
            message = f"{type(exc).__name__}: {exc}"
            run_async(lambda s: outbox.record_dead_letter(s, handler_name, eid, message))
            return False
        raise self.retry(exc=exc, countdown=delay.total_seconds()) from exc


@celery_app.task(name="core.replay_dead_letters")  # type: ignore[untyped-decorator]
def replay_dead_letters() -> int:
    _load_handlers()
    return _collect_then_send(outbox.replay_dead_letters)


def _load_handlers() -> None:
    from app.core.modules.registry import ModuleRegistry, discover

    ModuleRegistry(discover(settings.enabled_modules)).load_handlers()


@celery_app.task(name="core.clear_job_files")  # type: ignore[untyped-decorator]
def clear_job_files() -> dict[str, int]:
    """Files background jobs made, past the school's keeping time, and what a crash left."""
    from app.core.jobs.cleanup import sweep
    from app.core.modules.registry import ModuleRegistry, discover

    registry = ModuleRegistry(discover(settings.enabled_modules))
    return run_async(lambda sessions: sweep(sessions, registry))


@celery_app.task(name="audit.add_partitions")  # type: ignore[untyped-decorator]
def audit_add_partitions() -> list[str]:
    from app.modules.audit.verify import add_partitions

    return run_async(add_partitions)


@celery_app.task(name="audit.verify_chains")  # type: ignore[untyped-decorator]
def audit_verify_chains() -> int:
    """Returns how many organisations have a broken chain; each one is logged as an error,
    which Sentry turns into an alert where it is set up."""
    from app.modules.audit.verify import verify_all

    return sum(1 for r in run_async(verify_all) if not r.ok)


@celery_app.task(name="people.end_leavers")  # type: ignore[untyped-decorator]
def people_end_leavers() -> int:
    """Staff whose leaving date has come lose access; runs hourly so a date is met that day."""
    from app.modules.people.staff import end_leavers

    return run_async(end_leavers)


def _fan_out(job: str) -> int:
    """Queue one task per school for a nightly fee job, so each school has its own
    transaction and time limit and one school's failure is retried alone."""
    from app.modules.fees.jobs import india_today, schools_for

    today = india_today().isoformat()
    pairs = run_async(lambda sessions: schools_for(sessions, job))
    for org_id, school_id in pairs:
        fees_school_job.apply_async(args=[job, str(org_id), str(school_id), today], queue="finance")
    return len(pairs)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="fees.school_job", bind=True, max_retries=2
)
def fees_school_job(self: Any, job: str, org_id: str, school_id: str, today: str) -> int:
    from datetime import date

    from app.core.modules.registry import ModuleRegistry, discover
    from app.modules.fees.jobs import run_for_school

    registry = ModuleRegistry(discover(settings.enabled_modules))
    try:
        return run_async(
            lambda sessions: run_for_school(
                sessions,
                job,
                uuid.UUID(org_id),
                uuid.UUID(school_id),
                registry,
                date.fromisoformat(today),
            )
        )
    except Exception as exc:
        raise self.retry(exc=exc, countdown=600) from exc


@celery_app.task(name="fees.late_fees")  # type: ignore[untyped-decorator]
def fees_late_fees() -> int:
    """Late fees for every school with a late-fee rule, one task per school."""
    return _fan_out("late_fees")


@celery_app.task(name="fees.reconcile")  # type: ignore[untyped-decorator]
def fees_reconcile() -> int:
    """Yesterday's gateway payments against our receipts, one task per school with a gateway."""
    return _fan_out("reconcile")


@celery_app.task(name="comms.jobs")  # type: ignore[untyped-decorator]
def comms_jobs() -> int:
    from app.core.modules.registry import ModuleRegistry, discover
    from app.modules.comms.jobs import every_few_minutes

    registry = ModuleRegistry(discover(settings.enabled_modules))
    return run_async(lambda sessions: every_few_minutes(sessions, registry))


@celery_app.task(name="comms.fee_reminders")  # type: ignore[untyped-decorator]
def comms_fee_reminders() -> int:
    """Fee reminders, one task per school with invoices."""
    return _fan_out("fee_reminders")
