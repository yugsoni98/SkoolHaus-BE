"""Fee work that runs as a background job for a large school."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic.models import AcademicYear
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
