"""A job that fails keeps its error's details, so a screen can say what to fix (which
sections aren't ready, which periods clash) as it does when the route refuses."""

from typing import Any

from httpx import AsyncClient

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import Conflict
from app.core.jobs import service as jobs
from tests.access_helpers import make_org_setup
from tests.identity_helpers import bearer, token_for
from tests.jobs_helpers import finish

KIND = "tests.refused_with_details"


@jobs.job_kind(KIND)
async def _refuse(db: Any, job: Any, progress: Any) -> dict[str, Any]:
    raise Conflict("Fix these first", code="tests.clashes", details={"clashes": [{"day": 1}]})


async def test_a_failed_job_keeps_its_error_details(client: AsyncClient) -> None:
    setup = await make_org_setup()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        with tenant_scope(TenantContext(org_id=setup.org_id, user_id=setup.owner_id)):
            job = await jobs.enqueue(
                db, KIND, {}, org_id=setup.org_id, account_id=setup.owner_id, school_id=None
            )
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    failed = await finish(client, setup.org_id, owner, str(job.id))
    assert failed["status"] == "failed"
    assert failed["result"] is None
    assert failed["error"] == {
        "code": "tests.clashes",
        "message": "Fix these first",
        "details": {"clashes": [{"day": 1}]},
    }
