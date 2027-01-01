"""Files in and out of background jobs.

An upload a job reads (an import sheet) is kept in the files storage and named in the job's
params as upload_file_id; the runner removes it when the job ends, done or failed. A file a
job makes (an export) is saved the same way and its id goes into the job's result as
file_id; GET /jobs/{id} then gives the person who started the job a short-lived download
link, and nobody else sees the job at all.

Neither is kept for ever: the nightly clean-up (app/core/jobs/cleanup.py) clears a job's
file once the school's keeping time is over, and anything a crash left behind.
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.files import storage
from app.core.files.models import FileObject
from app.core.http.errors import NotFound
from app.core.jobs.models import Job

UPLOAD = "upload_file_id"


async def keep_upload(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    data: bytes,
    name: str,
    account_id: uuid.UUID,
) -> dict[str, str]:
    """Store an upload for a job; merge what this returns into the job's params."""
    row = await storage.save_job_input(db, org_id, school_id, data, name, account_id)
    return {UPLOAD: str(row.id)}


async def read_upload(db: AsyncSession, job: Job) -> bytes:
    raw = job.params.get(UPLOAD)
    row = await db.get(FileObject, uuid.UUID(str(raw))) if raw else None
    if row is None:
        raise NotFound("The uploaded file is gone; upload it again", code="file.not_found")
    return await storage.read(row)


async def file_result(
    db: AsyncSession, job: Job, data: bytes, name: str, content_type: str, **extra: Any
) -> dict[str, Any]:
    """Save a file the job made and return the job's result pointing at it."""
    row = await storage.save_generated(
        db, job.org_id, job.school_id, data, name, content_type, job.account_id, storage.JOB_OUTPUT
    )
    return {"file_id": str(row.id), "file_name": name, "file_size": len(data), **extra}
