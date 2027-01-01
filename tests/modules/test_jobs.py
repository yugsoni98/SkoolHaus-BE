"""Heavy work as background jobs: invoice runs, the timetable solver and results. The
starter follows a job by its id; nobody else can see it; a failed job says why."""

import uuid

from httpx import AsyncClient
from sqlalchemy import text

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.jobs import service as jobs
from tests.comms_helpers import run_events
from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.fees_helpers import F, fee_school, kid, staff
from tests.modules.test_timetable import TT, tt_school

J = "/api/v1/jobs"


async def _run(org_id: uuid.UUID) -> int:
    return await run_events(org_id, jobs.EVENT)


async def _actions(org_id: uuid.UUID) -> list[str]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        return list(
            (
                await db.execute(
                    text("SELECT action FROM audit_event WHERE action LIKE 'job.%' ORDER BY seq")
                )
            ).scalars()
        )


async def test_invoice_run_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await kid(client, owner, setup, secs["Class 2 A"]["id"], "Bela")
    r = await client.post(
        f"{F}/invoices/generate",
        headers=owner,
        params={"year_id": year["id"], "dry_run": "false", "background": "true"},
    )
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    assert job["status"] == "queued"
    assert job["kind"] == "fees.invoices.generate"
    # Nothing is invoiced until the worker runs it.
    listed = await client.get(
        f"{F}/invoices", headers=owner, params={"school_id": str(setup.jaipur)}
    )
    assert listed.json()["items"] == []

    # Someone else in the same school can't follow it, even with the same rights.
    desk = await staff(setup, "accountant")
    assert (await client.get(f"{J}/{job['id']}", headers=desk)).status_code == 404

    assert await _run(setup.org_id) == 1
    done = (await client.get(f"{J}/{job['id']}", headers=owner)).json()
    assert done["status"] == "done", done
    assert done["progress"] == 100
    assert done["result"]["dry_run"] is False
    assert done["result"]["invoices"] >= 2
    assert done["finished_at"]
    listed = await client.get(
        f"{F}/invoices", headers=owner, params={"school_id": str(setup.jaipur)}
    )
    assert len(listed.json()["items"]) == done["result"]["invoices"]
    # Running the event again changes nothing.
    assert await _run(setup.org_id) == 0
    assert await _actions(setup.org_id) == ["job.queued", "job.done"]

    # The old way, in the request, still works for a small school.
    again = await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "true"}
    )
    assert again.status_code == 200
    assert again.json()["already_issued"] == done["result"]["invoices"]


async def test_timetable_solver_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _secs, _teachers, _subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    r = await client.post(
        f"{TT}/timetables/{tt['id']}/generate", headers=owner, params={"background": "true"}
    )
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    await _run(setup.org_id)
    done = (await client.get(f"{J}/{job['id']}", headers=owner)).json()
    assert done["status"] == "done", done
    assert done["result"]["unplaced"] == 0
    grid = (await client.get(f"{TT}/timetables/{tt['id']}", headers=owner)).json()
    assert len(grid["slots"]) == done["result"]["placed"]
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        actors = (
            await db.execute(
                text(
                    "SELECT actor_account_id FROM audit_event WHERE action = 'timetable.generated'"
                )
            )
        ).scalars()
        # The solver's audit row names the person who started it, not the worker.
        assert list(actors) == [setup.owner_id]


async def test_results_in_the_background(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    for subj in s.subjects:
        await fill(client, s.owner, s, comp["TH"], subj, [60, 50, 40])
    r = await client.post(
        f"{X}/plans/{p['id']}/compute", headers=s.owner, json={}, params={"background": "true"}
    )
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    await _run(s.setup.org_id)
    done = (await client.get(f"{J}/{job['id']}", headers=s.owner)).json()
    assert done["status"] == "done", done
    assert done["result"] == {"counts": {"incomplete": 3}}


async def test_a_failed_job_says_why_and_leaves_nothing(client: AsyncClient) -> None:
    from tests.access_helpers import make_org_setup
    from tests.identity_helpers import bearer, token_for

    setup = await make_org_setup()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        with tenant_scope(TenantContext(org_id=setup.org_id, user_id=setup.owner_id)):
            job = await jobs.enqueue(
                db,
                "exams.compute",
                {
                    "plan_id": str(uuid.uuid4()),
                    "section_ids": [str(uuid.uuid4())],
                    "on": "2027-01-01",
                },
                org_id=setup.org_id,
                account_id=setup.owner_id,
                school_id=setup.jaipur,
            )
    await _run(setup.org_id)
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    failed = (await client.get(f"{J}/{job.id}", headers=owner)).json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "record.not_found"
    assert failed["result"] is None
    assert await _actions(setup.org_id) == ["job.queued", "job.failed"]
    # A failed job is not run again by itself.
    assert await _run(setup.org_id) == 0
    assert (await client.get(f"{J}/{uuid.uuid4()}", headers=owner)).status_code == 404
