"""Fee work that runs as a background job for a large school: the invoice run and the fee
reports."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic.models import AcademicYear
from app.modules.access.actor import Actor
from app.modules.fees import invoices
from app.modules.fees.settings import FeesSettings

GENERATE = "fees.invoices.generate"


@job_kind(GENERATE)
async def generate_invoices(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    year = await db.get(AcademicYear, uuid.UUID(p["year_id"]))
    if year is None:
        raise NotFound(code="record.not_found")
    return await invoices.generate(
        db,
        year,
        date.fromisoformat(p["up_to"]),
        bool(p["dry_run"]),
        FeesSettings.model_validate(p["settings"]),
        job.account_id,
    )


REPORT = "fees.report"
R_R = "fees.report.read"


async def report_file(
    db: AsyncSession, actor: Actor, report: str, p: dict[str, Any]
) -> tuple[bytes, str, dict[str, Any]]:
    """One of the fee reports as CSV, audited as a download as it always was. p holds the
    report's own inputs as text (school_id or year_id, dates, min_days, the RTE cap)."""
    from app.core.clock import school_today
    from app.modules.audit.writer import audit_download
    from app.modules.fees import reports

    def day(key: str) -> date:
        return date.fromisoformat(p[key]) if p.get(key) else school_today()

    if report == "rte_claim":
        year = await db.get(AcademicYear, uuid.UUID(p["year_id"]))
        if year is None or not actor.scope_for(R_R).covers_school(year.school_id):
            raise NotFound(code="record.not_found")
        body, summary = await reports.rte_claim(db, year, int(p.get("cap") or 0))
        await audit_download(
            db,
            "fees.rte_claim",
            fmt="csv",
            target_type="academic_year",
            target_id=year.id,
            school_id=year.school_id,
            details=summary,
        )
        return body.encode("utf-8-sig"), f"rte-claim-{year.name}.csv", summary
    school_id = uuid.UUID(p["school_id"])
    if not actor.scope_for(R_R).covers_school(school_id):
        raise NotFound(code="record.not_found")
    if report == "day_book":
        on = day("on")
        body, summary = await reports.day_book(db, school_id, on)
        await audit_download(
            db, "fees.day_book", fmt="csv", school_id=school_id, details=summary, on=on
        )
        return body.encode("utf-8-sig"), f"day-book-{on.isoformat()}.csv", summary
    if report == "collection":
        start, end = day("start"), day("end")
        body, summary = await reports.collection(db, school_id, start, end)
        await audit_download(
            db,
            "fees.collection",
            fmt="csv",
            school_id=school_id,
            details=summary,
            start=start,
            end=end,
        )
        name = f"collection-{start.isoformat()}-to-{end.isoformat()}.csv"
        return body.encode("utf-8-sig"), name, summary
    if report == "defaulters":
        as_of, min_days = day("as_of"), int(p.get("min_days") or 0)
        with_phone = actor.has("people.guardian.read")
        body, summary = await reports.defaulters(db, school_id, as_of, max(min_days, 0), with_phone)
        await audit_download(
            db,
            "fees.defaulters",
            fmt="csv",
            school_id=school_id,
            details={**summary, "with_phone": with_phone},
            as_of=as_of,
            min_days=min_days,
        )
        return body.encode("utf-8-sig"), f"defaulters-{as_of.isoformat()}.csv", summary
    raise NotFound(code="record.not_found")


@job_kind(REPORT)
async def fee_report(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    from app.core.jobs.files import file_result
    from app.modules.access.job_actor import acting_as

    async with acting_as(db, job) as actor:
        data, name, summary = await report_file(db, actor, job.params["report"], job.params)
    return await file_result(db, job, data, name, "text/csv; charset=utf-8", summary=summary)
