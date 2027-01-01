"""The audit log download as a background job, for a search that finds many rows. In the
background it takes up to 50,000 rows instead of the request's 5,000."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jobs.files import file_result
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.access.job_actor import acting_as

EXPORT = "audit.export"
BACKGROUND_MAX = 50_000


@job_kind(EXPORT)
async def export(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    from app.core.http.errors import Forbidden
    from app.modules.audit.router import READ, Filters, events_file

    async with acting_as(db, job) as actor:
        if not actor.has(READ):
            raise Forbidden(details={"missing": [READ]})
        f = Filters.model_validate(job.params["filters"])
        data, rows, more = await events_file(db, actor, f, BACKGROUND_MAX)
    return await file_result(
        db, job, data, "audit-log.csv", "text/csv; charset=utf-8", rows=rows, cut_at_limit=more
    )
