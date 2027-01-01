"""Background jobs: work too heavy for a request (an invoice run, the timetable solver,
results) runs in the worker, and the person who started it follows it by its id.

A route checks who may start the work and everything it needs, then calls enqueue(),
which writes the job and an outbox event in the request's own transaction, so the job
runs only if the request commits. The worker runs the job's kind under the starter's
organisation and account, inside a savepoint: a job that fails leaves nothing half done
and is marked failed with the reason, and is not retried by itself. Starting a job and
its end are both audited. Each module registers its kinds with @job_kind in its own
jobs.py (listed as the module's event_handlers, so the worker loads it).
"""

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.events.handlers import on
from app.core.events.outbox import emit
from app.core.http.errors import AppError, ValidationFailed
from app.core.jobs.models import Job
from app.core.logging import get_logger

log = get_logger(__name__)
EVENT = "core.job.queued"
# After a job ends its upload's row is gone; the stored bytes go once that has committed.
DISCARD = "core.job.upload_discarded"

Progress = Callable[[int], Awaitable[None]]
JobFunc = Callable[[AsyncSession, Job, Progress], Awaitable[dict[str, Any]]]
KINDS: dict[str, JobFunc] = {}


def job_kind(name: str) -> Callable[[JobFunc], JobFunc]:
    def register(fn: JobFunc) -> JobFunc:
        KINDS[name] = fn
        return fn

    return register


async def enqueue(
    db: AsyncSession,
    kind: str,
    params: dict[str, Any],
    *,
    org_id: uuid.UUID,
    account_id: uuid.UUID,
    school_id: uuid.UUID | None,
) -> Job:
    """Queue a job in the caller's transaction. The caller has already checked access."""
    if kind not in KINDS:
        raise ValidationFailed(f"unknown job {kind}", code="job.unknown_kind")
    from app.modules.audit.writer import audit

    job = Job(
        org_id=org_id,
        school_id=school_id,
        account_id=account_id,
        kind=kind,
        status="queued",
        progress=0,
        params=params,
    )
    db.add(job)
    await db.flush()
    await emit(db, EVENT, {"job_id": str(job.id)}, org_id=org_id)
    await audit(db, "job.queued", target_type="job", target_id=job.id, changes={"kind": kind})
    return job


def out(job: Job, file_url: str | None = None) -> dict[str, Any]:
    # A failed job keeps its error's details (such as which sections aren't ready) where
    # a done job keeps its result, so the screen can say what to fix as the route would.
    failed = job.status == "failed"
    error = None
    if job.error:
        details = (job.result or {}).get("error_details") if failed else None
        error = {"code": job.error_code, "message": job.error, "details": details or {}}
    return {
        "id": str(job.id),
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "result": None if failed else job.result,
        "error": error,
        "file_url": file_url,
        # The job's file was cleared away after the school's keeping time (or never came).
        "file_expired": bool((job.result or {}).get("file_expired")) and not failed,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def accepted(job: Job) -> dict[str, Any]:
    """What a route answers when it queued a job instead of doing the work."""
    return {"job": out(job)}


async def _mark(
    sessions: async_sessionmaker[AsyncSession], org_id: uuid.UUID, job_id: uuid.UUID, **values: Any
) -> None:
    """Commit a status or progress change at once, so the person polling sees it."""
    async with sessions() as s, s.begin():
        await apply_tenant(s, org_id)
        await s.execute(update(Job).where(Job.id == job_id).values(**values))


@on(EVENT, queue="documents")
async def run_job(session: AsyncSession, payload: dict[str, Any]) -> None:
    from app.core.telemetry import report_exception
    from app.modules.audit.writer import audit

    job_id = uuid.UUID(payload["job_id"])
    job = await session.get(Job, job_id)
    if job is None or job.status in ("done", "failed"):
        return
    sessions = async_sessionmaker(session.bind, expire_on_commit=False)
    await _mark(
        sessions, job.org_id, job.id, status="running", started_at=datetime.now(UTC), progress=5
    )

    async def progress(pct: int) -> None:
        await _mark(sessions, job.org_id, job.id, progress=max(5, min(int(pct), 99)))

    ctx = TenantContext(
        org_id=job.org_id,
        user_id=job.account_id,
        current_school_id=job.school_id,
        school_ids=(job.school_id,) if job.school_id else (),
    )
    values: dict[str, Any] = {"finished_at": datetime.now(UTC)}
    fn = KINDS.get(job.kind)
    try:
        if fn is None:
            raise AppError("This kind of job is no longer offered", code="job.unknown_kind")
        async with session.begin_nested():
            with tenant_scope(ctx):
                result = await fn(session, job, progress)
        # Stored as JSON: ids and dates become text, as the API would send them.
        values.update(
            status="done", progress=100, result=json.loads(json.dumps(result, default=str))
        )
    except AppError as exc:
        values.update(status="failed", error=exc.message[:500], error_code=exc.code)
        if exc.details:
            details = json.loads(json.dumps(exc.details, default=str))
            values["result"] = {"error_details": details}
    except Exception as exc:
        log.error("job_failed", kind=job.kind, job_id=str(job.id), exc_info=exc)
        report_exception(exc)
        values.update(status="failed", error="Something went wrong", error_code="server.error")
    values["finished_at"] = datetime.now(UTC)
    if "result" in values and isinstance(values["result"], dict):
        file_id = values["result"].pop("file_id", None)
        if file_id:
            values["file_id"] = uuid.UUID(str(file_id))
    await session.execute(update(Job).where(Job.id == job.id).values(**values))
    await _discard_upload(session, job)
    with tenant_scope(ctx):
        await audit(
            session,
            f"job.{values['status']}",
            target_type="job",
            target_id=job.id,
            changes={
                "kind": job.kind,
                **({"error": values["error_code"]} if "error" in values else {}),
            },
        )


async def _discard_upload(session: AsyncSession, job: Job) -> None:
    """The upload a job read is not kept once the job has ended, whatever the outcome."""
    from app.core.files.models import FileObject
    from app.core.jobs.files import UPLOAD

    raw = (job.params or {}).get(UPLOAD)
    row = await session.get(FileObject, uuid.UUID(str(raw))) if raw else None
    if row is None:
        return
    key = row.storage_key
    await session.delete(row)
    await session.flush()
    await emit(session, DISCARD, {"keys": [key]}, org_id=job.org_id)


@on(DISCARD, queue="documents")
async def remove_upload(_session: AsyncSession, payload: dict[str, Any]) -> None:
    from app.core.files import storage

    await storage.delete_keys([str(k) for k in payload.get("keys", [])])
