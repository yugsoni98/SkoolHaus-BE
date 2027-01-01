"""The school calendar import as a background job, for a long file: the CSV is kept in the
files storage for the job and removed when it ends."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jobs.files import read_upload
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic import calendar, years
from app.modules.academic.models import AcademicYear
from app.modules.academic.scope import check_school
from app.modules.access.job_actor import acting_as

CALENDAR_IMPORT = "academic.calendar.import"
MANAGE = "academic.calendar.manage"


async def calendar_import(
    db: AsyncSession, year: AcademicYear, text: str, dry_run: bool, account_id: uuid.UUID
) -> dict[str, object]:
    """All rows or none: with errors nothing is saved, and every bad line is listed."""
    good, errors = calendar.parse_import(text, year)
    saved = 0
    if not errors and not dry_run:
        for values in good:
            await calendar.add_entry(db, year, values, account_id)
            saved += 1
    return {
        "rows": len(good) + len(errors),
        "valid": len(good),
        "errors": errors,
        "saved": saved,
        "dry_run": dry_run,
    }


@job_kind(CALENDAR_IMPORT)
async def run_calendar_import(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    year = await years.get_year(db, uuid.UUID(job.params["year_id"]))
    async with acting_as(db, job) as actor:
        check_school(actor, MANAGE, year.school_id)
        text = (await read_upload(db, job)).decode("utf-8")
        return await calendar_import(db, year, text, bool(job.params["dry_run"]), job.account_id)
