"""Nightly fee jobs, one school at a time. Each school runs in its own transaction (and, from
the worker, its own task), so an error in one school is logged and rolled back there without
touching the others, and no single run has to fit every school into one time limit."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Select, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.logging import get_logger

log = get_logger("fees.jobs")
IST = ZoneInfo("Asia/Kolkata")

Sessions = async_sessionmaker[AsyncSession]
SchoolWork = Callable[[AsyncSession, uuid.UUID, uuid.UUID], Awaitable[int]]


def _schools_query(job: str) -> Select[Any]:
    from app.modules.fees.models import GatewayAccount, Invoice, LateFeeRule

    if job == "late_fees":
        return select(LateFeeRule.school_id).distinct()
    if job == "reconcile":
        return select(GatewayAccount.school_id).distinct()
    if job == "fee_reminders":
        return select(Invoice.school_id).distinct()
    raise ValueError(f"unknown fee job {job}")


async def schools_for(sessions: Sessions, job: str) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Every (organisation, school) the job has work in, read in one short transaction."""
    pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
    async with sessions() as db, db.begin():
        orgs = (await db.execute(text("SELECT org_id FROM tenant_route"))).scalars().all()
        for org_id in orgs:
            await apply_tenant(db, org_id)
            with tenant_scope(TenantContext(org_id=org_id)):
                schools = (await db.execute(_schools_query(job))).scalars().all()
            pairs += [(org_id, sid) for sid in schools]
        await apply_tenant(db, None)
    return pairs


def india_today() -> date:
    from app.core.clock import school_today

    return school_today()


def _work(job: str, registry: Any, today: date) -> SchoolWork:

    async def late_fees(db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID) -> int:
        from app.modules.fees.invoices import apply_late_fees

        return await apply_late_fees(db, school_id, today)

    async def reconcile(db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID) -> int:
        from app.modules.fees.reconcile import reconcile_school
        from app.modules.fees.settings import FeesSettings
        from app.modules.platform import settings_store

        async def settings_for(sid: uuid.UUID) -> FeesSettings:
            s: FeesSettings = await settings_store.read(db, registry, org_id, sid, "fees")
            return s

        await reconcile_school(db, school_id, today - timedelta(days=1), settings_for)
        return 1

    async def fee_reminders(db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID) -> int:
        from app.modules.comms.events import fee_reminders as remind

        return await remind(db, school_id, today, registry)

    return {"late_fees": late_fees, "reconcile": reconcile, "fee_reminders": fee_reminders}[job]


async def run_for_school(
    sessions: Sessions,
    job: str,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    registry: Any = None,
    today: date | None = None,
) -> int:
    """One job for one school, in its own transaction. `today` is India's date when the
    night's run started, so a task that waits in the queue past midnight keeps its day."""
    work = _work(job, registry, today or india_today())
    async with sessions() as db, db.begin():
        await apply_tenant(db, org_id)
        with tenant_scope(TenantContext(org_id=org_id)):
            return await work(db, org_id, school_id)


async def run_each_school(sessions: Sessions, job: str, registry: Any = None) -> dict[str, Any]:
    """The job for every school in this process, one transaction each. A school that fails
    is logged and counted; the rest carry on."""
    done, failed, total = 0, [], 0
    today = india_today()
    for org_id, school_id in await schools_for(sessions, job):
        try:
            total += await run_for_school(sessions, job, org_id, school_id, registry, today)
            done += 1
        except Exception as exc:  # one school's trouble must not stop the others
            log.error(
                "fee_job_failed",
                job=job,
                org_id=str(org_id),
                school_id=str(school_id),
                error_type=type(exc).__name__,
            )
            failed.append(str(school_id))
    return {"schools": done, "failed": failed, "total": total}
