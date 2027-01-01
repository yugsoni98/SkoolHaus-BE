"""Working out results as a background job, for a whole class at once."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic.models import Section
from app.modules.exams import service
from app.modules.exams.models import AssessmentPlan
from app.modules.exams.settings import ExamsSettings

COMPUTE = "exams.compute"


@job_kind(COMPUTE)
async def compute(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    plan = await db.get(AssessmentPlan, uuid.UUID(job.params["plan_id"]))
    ids = [uuid.UUID(s) for s in job.params["section_ids"]]
    sections = list((await db.execute(select(Section).where(Section.id.in_(ids)))).scalars())
    if plan is None or not sections:
        raise NotFound(code="record.not_found")
    cfg = ExamsSettings.model_validate(job.params.get("settings") or {})
    return {
        "counts": await service.compute(
            db, plan, sections, date.fromisoformat(job.params["on"]), cfg=cfg
        )
    }
