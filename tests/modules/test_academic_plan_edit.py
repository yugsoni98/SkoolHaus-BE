from httpx import AsyncClient
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.people.models import ElectiveChoice
from tests.people_helpers import A, P, add_student, school_year


async def _choices(org_id: object, enrolment_id: str) -> list[str]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)  # type: ignore[arg-type]
        rows = await db.execute(
            select(ElectiveChoice.class_subject_id).where(
                ElectiveChoice.enrolment_id == enrolment_id
            )
        )
        return [str(x) for x in rows.scalars()]


async def test_editing_a_plan_keeps_pupils_electives(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client, grades=("6", "6"), sections=1)
    class_id = secs["Class 6 A"]["class_id"]
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    enr = kid["enrolment"]["id"]
    plan = (await client.get(f"{A}/classes/{class_id}/plan", headers=owner)).json()
    sanskrit = next(ln for ln in plan["lines"] if ln["requirement"] == "elective")
    r = await client.put(
        f"{P}/enrolments/{enr}/electives",
        headers=owner,
        json={"class_subject_ids": [sanskrit["id"]]},
    )
    assert r.status_code == 200, r.text
    assert await _choices(setup.org_id, enr) == [sanskrit["id"]]

    # Change the periods of every subject and save the plan again.
    body = {
        "groups": plan["groups"],
        "lines": [
            {k: v for k, v in ln.items() if k != "id"} | {"periods_per_week": 5}
            for ln in plan["lines"]
        ],
        "allow_problems": True,
    }
    saved = await client.put(f"{A}/classes/{class_id}/plan", headers=owner, json=body)
    assert saved.status_code == 200, saved.text
    again = next(ln for ln in saved.json()["lines"] if ln["subject_id"] == sanskrit["subject_id"])
    assert again["id"] == sanskrit["id"]  # the same row, changed in place
    assert again["periods_per_week"] == 5
    assert await _choices(setup.org_id, enr) == [sanskrit["id"]]

    # Taking the subject out of the plan removes the choice, and only then.
    body["lines"] = [ln for ln in body["lines"] if ln["subject_id"] != sanskrit["subject_id"]]
    body["groups"] = []
    for ln in body["lines"]:
        ln["group_key"] = None
    cut = await client.put(f"{A}/classes/{class_id}/plan", headers=owner, json=body)
    assert cut.status_code == 200, cut.text
    assert cut.json()["groups"] == []
    assert await _choices(setup.org_id, enr) == []
