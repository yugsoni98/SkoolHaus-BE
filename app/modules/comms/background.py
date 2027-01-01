"""Publishing a notice as a background job: working out who it reaches and writing an inbox
entry and a message for each can take a while for a whole school."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.access.actor import Actor
from app.modules.access.job_actor import acting_as
from app.modules.comms import notices
from app.modules.comms.models import Notice
from app.modules.comms.settings import CommsSettings

PUBLISH = "comms.notice.publish"
N_P = "comms.notice.publish"


def may_publish(actor: Actor, school_id: uuid.UUID, audience: str, section_ids: list[Any]) -> None:
    """The whole school, or a notice only to sections this person publishes to."""
    scope = actor.scope_for(N_P)
    if scope.covers_school(school_id):
        return
    sections = [uuid.UUID(str(s)) for s in section_ids]
    if audience != "sections" or not sections or not set(sections) <= scope.sections:
        raise NotFound(code="record.not_found")


async def publish_notice(
    db: AsyncSession, row: Notice, actor_id: uuid.UUID, cfg: CommsSettings
) -> dict[str, Any]:
    reached, by_text = await notices.publish(db, row, actor_id, cfg)
    return {**notices.notice_out(row), "reached": reached, "by_text": by_text}


@job_kind(PUBLISH)
async def publish(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    row = await db.get(Notice, uuid.UUID(job.params["notice_id"]))
    if row is None or row.audience == "results":
        raise NotFound(code="record.not_found")
    async with acting_as(db, job) as actor:
        may_publish(actor, row.school_id, row.audience, row.section_ids)
        cfg = CommsSettings.model_validate(job.params["settings"])
        return await publish_notice(db, row, job.account_id, cfg)
