"""Starting a background job for the signed-in person, and acting as them inside it.

The route checks who may start the work, as it always has; start() then queues the job
with what the worker needs to act as the same person: their kind of account, the school
they were working in and whether it was a support session. Inside the job, acting_as()
loads their permissions again at run time (so access taken away since is respected) and
puts them on the audit context, so the job's audit rows read as the route's did.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.context import RequestMeta, _meta
from app.core.jobs import service as jobs
from app.core.jobs.models import Job
from app.modules.access import permissions
from app.modules.access.actor import Actor

BY = "_by"


async def start(
    db: AsyncSession,
    actor: Actor,
    response: Response,
    kind: str,
    params: dict[str, Any],
    school_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Queue the job (202) and answer as a route that queued work does."""
    by = {
        "kind": actor.kind,
        "school": str(actor.current_school_id) if actor.current_school_id else None,
        "supported_by": str(actor.impersonated_by) if actor.impersonated_by else None,
    }
    job = await jobs.enqueue(
        db,
        kind,
        {**params, BY: by},
        org_id=actor.org_id,
        account_id=actor.account_id,
        school_id=school_id,
    )
    response.status_code = 202
    return jobs.accepted(job)


@asynccontextmanager
async def acting_as(db: AsyncSession, job: Job) -> AsyncIterator[Actor]:
    by = (job.params or {}).get(BY) or {}
    supported_by = uuid.UUID(by["supported_by"]) if by.get("supported_by") else None
    eff = await permissions.effective(db, job.org_id, job.account_id)
    if supported_by is not None:
        eff = await permissions.without_sensitive(db, eff)
    eff = eff.within(await permissions.org_schools(db, job.org_id))
    actor = Actor(
        job.account_id,
        job.org_id,
        job.id,
        str(by.get("kind") or "staff"),
        eff,
        supported_by,
        uuid.UUID(by["school"]) if by.get("school") else None,
    )
    token = _meta.set(
        RequestMeta(
            account_id=actor.account_id, actor_kind=actor.kind, impersonated_by=supported_by
        )
    )
    try:
        yield actor
    finally:
        _meta.reset(token)
