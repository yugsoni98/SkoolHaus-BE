"""The timetable solver as a background job."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import Conflict, NotFound
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.audit.writer import audit
from app.modules.timetable import generate as gen
from app.modules.timetable.models import Timetable
from app.modules.timetable.settings import TimetableSettings

GENERATE = "timetable.generate"


async def generate_and_audit(
    db: AsyncSession, tt: Timetable, s: TimetableSettings, actor_id: uuid.UUID
) -> dict[str, Any]:
    out = await gen.generate(db, tt, s, actor_id)
    await audit(
        db,
        "timetable.generated",
        target_type="timetable",
        target_id=tt.id,
        changes={k: out[k] for k in ("lessons", "placed", "unplaced")},
    )
    return out


@job_kind(GENERATE)
async def generate(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    tt = await db.get(Timetable, uuid.UUID(job.params["timetable_id"]))
    if tt is None:
        raise NotFound(code="record.not_found")
    if tt.status != "draft":
        raise Conflict("Only a draft can be generated", code="timetable.not_draft")
    return await generate_and_audit(
        db, tt, TimetableSettings.model_validate(job.params["settings"]), job.account_id
    )


PUBLISH = "timetable.publish"


@job_kind(PUBLISH)
async def publish(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    """The clash check over every period, then the switch-over, as a job."""
    from app.modules.access.job_actor import acting_as
    from app.modules.timetable import service

    tt = await db.get(Timetable, uuid.UUID(job.params["timetable_id"]))
    async with acting_as(db, job) as actor:
        if tt is None or not actor.scope_for(PUBLISH).covers_school(tt.school_id):
            raise NotFound(code="record.not_found")
        tt = await service.publish(db, tt, job.account_id)
    return {"id": str(tt.id), "status": tt.status}
