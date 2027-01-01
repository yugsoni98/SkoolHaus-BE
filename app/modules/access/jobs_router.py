"""/api/v1/jobs: follow a background job you started. Nobody else's jobs are visible, not
even to an owner: a job's result belongs to the screen that started it."""

import uuid
from typing import Any

from fastapi import APIRouter

from app.core.files import storage
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.jobs.models import Job
from app.core.jobs.service import out
from app.modules.access.actor import CurrentActor, self_only

router = APIRouter()


@router.get("/{job_id}", dependencies=[self_only()])
async def get_job(job_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    job = await db.get(Job, job_id)
    if job is None or job.account_id != actor.account_id:
        raise NotFound(code="job.not_found")
    url = None
    if job.status == "done" and job.file_id is not None:
        url = "/api/v1/files/download?t=" + storage.link_token(
            job.org_id, job.file_id, actor.account_id
        )
    return out(job, url)
