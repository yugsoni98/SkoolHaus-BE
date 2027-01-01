"""Following a background job in tests: run what the worker would, read the job back and
download its file."""

import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.jobs import service as jobs
from tests.access_helpers import make_member
from tests.comms_helpers import run_events
from tests.identity_helpers import bearer, token_for

J = "/api/v1/jobs"


async def started(r: Any, kind: str) -> dict[str, Any]:
    assert r.status_code == 202, r.text
    job: dict[str, Any] = r.json()["job"]
    assert job["kind"] == kind
    assert job["status"] == "queued"
    return job


async def finish(
    client: AsyncClient, org_id: uuid.UUID, headers: dict[str, str], job_id: str
) -> dict[str, Any]:
    """Run queued jobs (and what they leave behind) as the worker would, then read the job."""
    await run_events(org_id, jobs.EVENT)
    await run_events(org_id, jobs.DISCARD)
    r = await client.get(f"{J}/{job_id}", headers=headers)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


async def download(client: AsyncClient, job: dict[str, Any]) -> bytes:
    assert job["status"] == "done", job
    assert job["file_url"], job
    r = await client.get(job["file_url"])
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"].startswith("attachment")
    return r.content


async def stranger(setup: Any, template: str = "org_owner") -> dict[str, str]:
    """Another account of the same organisation with the same rights as the starter."""
    acct = await make_member(setup, template)
    return bearer(await token_for(setup.org_id, acct))


async def cannot_follow(client: AsyncClient, setup: Any, job_id: str) -> None:
    other = await stranger(setup)
    assert (await client.get(f"{J}/{job_id}", headers=other)).status_code == 404


async def actions(org_id: uuid.UUID, like: str) -> list[str]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        rows = await db.execute(
            text("SELECT action FROM audit_event WHERE action LIKE :a ORDER BY seq"), {"a": like}
        )
        return list(rows.scalars())


async def actor_of(org_id: uuid.UUID, action: str) -> list[uuid.UUID]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        rows = await db.execute(
            text("SELECT actor_account_id FROM audit_event WHERE action = :a ORDER BY seq"),
            {"a": action},
        )
        return list(rows.scalars())


async def files_left(org_id: uuid.UUID) -> int:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        n = (
            await db.execute(
                text("SELECT count(*) FROM file_object WHERE content_type = :t"),
                {"t": "application/octet-stream"},
            )
        ).scalar()
        return int(n or 0)
