"""Nightly clean-up of files background jobs made and read.

A job's file (an export) can be downloaded for the school's keeping time (platform setting
job_file_days, 7 days unless the school changes it, 1 to 90). After that its stored bytes
and its file row go, and the job says the file has expired instead of giving a dead link.

Anything a crash left behind goes too, once it is a day old (no job runs that long):
- an upload a job read whose row is still there (the job never ended, or removing it
  failed);
- a job that was queued or running for more than a day is marked failed, so the screen
  following it stops waiting and its upload can go;
- stored bytes under the job folders with no file row at all (a job failed after saving
  its file, or a request failed after keeping its upload).

Each organisation is cleaned in its own transaction under its own tenant, so one
organisation's error is logged and the others still run. Stored bytes are removed only
after the rows that pointed at them are gone and committed; if removing them fails, the
next night's sweep of bytes without a row finds them again.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.files import storage
from app.core.files.models import FileObject
from app.core.jobs.files import UPLOAD
from app.core.jobs.models import Job
from app.core.logging import get_logger
from app.core.modules.registry import ModuleRegistry

log = get_logger("jobs.cleanup")
Sessions = async_sessionmaker[AsyncSession]

# Nothing a job makes or reads is younger than this when it is treated as left behind.
LEFT_BEHIND = timedelta(days=1)
ABANDONED = "This job stopped before it finished. Please start it again."


def _counts() -> dict[str, int]:
    return {"expired": 0, "abandoned": 0, "uploads": 0, "rows": 0, "orphans": 0}


async def sweep(
    sessions: Sessions, registry: ModuleRegistry, now: datetime | None = None
) -> dict[str, int]:
    """Clean every organisation, one at a time. Answers what was cleared in all."""
    now = now or datetime.now(UTC)
    async with sessions() as db, db.begin():
        orgs = list((await db.execute(text("SELECT org_id FROM tenant_route"))).scalars())
    total = _counts()
    for org_id in orgs:
        try:
            done = await sweep_org(sessions, registry, org_id, now)
        except Exception as exc:
            log.error("job_files_cleanup_failed", org_id=str(org_id), exc_info=exc)
            continue
        for k, v in done.items():
            total[k] += v
    return total


async def _keep_days(
    db: AsyncSession,
    registry: ModuleRegistry,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    cache: dict[uuid.UUID | None, int],
) -> int:
    if school_id not in cache:
        from app.modules.platform import settings_store

        s = await settings_store.read(db, registry, org_id, school_id, "platform")
        cache[school_id] = int(s.job_file_days)
    return cache[school_id]


async def sweep_org(
    sessions: Sessions, registry: ModuleRegistry, org_id: uuid.UUID, now: datetime
) -> dict[str, int]:
    """Clean one organisation's job files. Answers what was cleared."""
    from app.modules.audit.writer import audit

    counts = _counts()
    keys: list[str] = []
    old = now - LEFT_BEHIND
    async with sessions() as db, db.begin():
        await apply_tenant(db, org_id)
        with tenant_scope(TenantContext(org_id=org_id)):
            # Jobs that never ended: the worker died, or the job's event was lost.
            stuck = (
                await db.execute(
                    update(Job)
                    .where(Job.status.in_(("queued", "running")), Job.created_at < old)
                    .values(
                        status="failed",
                        error=ABANDONED,
                        error_code="job.abandoned",
                        finished_at=now,
                    )
                    .returning(Job.id, Job.kind)
                )
            ).all()
            for job_id, kind in stuck:
                await audit(
                    db,
                    "job.failed",
                    target_type="job",
                    target_id=job_id,
                    changes={"kind": kind, "error": "job.abandoned"},
                )
            counts["abandoned"] = len(stuck)

            # Files past the school's keeping time.
            cache: dict[uuid.UUID | None, int] = {}
            done = (
                await db.execute(
                    select(Job).where(Job.file_id.is_not(None), Job.finished_at.is_not(None))
                )
            ).scalars()
            for job in list(done):
                days = await _keep_days(db, registry, org_id, job.school_id, cache)
                assert job.finished_at is not None
                if job.finished_at > now - timedelta(days=days):
                    continue
                row = await db.get(FileObject, job.file_id)
                if row is not None:
                    keys.append(row.storage_key)
                    await db.delete(row)
                job.result = {
                    **(job.result or {}),
                    "file_expired": True,
                    "file_expired_on": now.date().isoformat(),
                }
                job.file_id = None
                counts["expired"] += 1

            # Uploads still kept although no job that is still going reads them.
            live = {
                str((p or {}).get(UPLOAD))
                for p in (
                    await db.execute(
                        select(Job.params).where(Job.status.in_(("queued", "running")))
                    )
                ).scalars()
            }
            uploads = (
                await db.execute(
                    select(FileObject).where(
                        FileObject.storage_key.like(f"{org_id}/{storage.JOB_INPUT}/%"),
                        FileObject.created_at < old,
                    )
                )
            ).scalars()
            for row in list(uploads):
                if str(row.id) in live:
                    continue
                keys.append(row.storage_key)
                await db.delete(row)
                counts["uploads"] += 1

            # A job's file row that no job points at any more.
            pointed = select(Job.file_id).where(Job.file_id.is_not(None))
            strays = (
                await db.execute(
                    select(FileObject).where(
                        FileObject.storage_key.like(f"{org_id}/{storage.JOB_OUTPUT}/%"),
                        FileObject.created_at < old,
                        FileObject.id.not_in(pointed),
                    )
                )
            ).scalars()
            for row in list(strays):
                keys.append(row.storage_key)
                await db.delete(row)
                counts["rows"] += 1
            await db.flush()
            if any(counts.values()):
                await audit(
                    db,
                    "job.files_cleared",
                    target_type="organisation",
                    target_id=org_id,
                    changes=dict(counts),
                )
        await apply_tenant(db, None)
    # The rows are gone and committed; now the bytes.
    await storage.delete_keys(keys)
    counts["orphans"] = await _orphans(sessions, org_id, now)
    return counts


async def _orphans(sessions: Sessions, org_id: uuid.UUID, now: datetime) -> int:
    """Stored bytes under the organisation's job folders with no file row, a day old."""
    cutoff = (now - LEFT_BEHIND).timestamp()
    stored = [k for k, at in await storage.list_keys(f"{org_id}/jobs/") if at < cutoff]
    if not stored:
        return 0
    known: set[str] = set()
    async with sessions() as db, db.begin():
        await apply_tenant(db, org_id)
        with tenant_scope(TenantContext(org_id=org_id)):
            for i in range(0, len(stored), 500):
                chunk = stored[i : i + 500]
                found = await db.execute(
                    select(FileObject.storage_key).where(FileObject.storage_key.in_(chunk))
                )
                known.update(found.scalars())
        await apply_tenant(db, None)
    gone = [k for k in stored if k not in known]
    await storage.delete_keys(gone)
    return len(gone)
