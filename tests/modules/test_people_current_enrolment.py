import uuid
from datetime import date, timedelta

from httpx import AsyncClient

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.people.students import current_enrolment
from tests.academic_helpers import make_year
from tests.people_helpers import A, P, add_student, school_year


async def test_current_enrolment_is_the_active_years(client: AsyncClient) -> None:
    """A pupil with a place last year (never closed) and one this year: the active year's
    place is the current one, whatever order the rows come back in."""
    setup, owner, year, secs = await school_year(client, grades=("6", "7"), sections=1)
    this_start = date.fromisoformat(str(year["start_date"]))
    last = await make_year(
        client,
        owner,
        setup.jaipur,
        start=this_start - timedelta(days=365),
        end_date=str(this_start - timedelta(days=1)),
        board="cbse",
    )
    await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": last["id"], "from_grade": "6", "to_grade": "6", "sections": 1},
    )
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": last["id"]})
    ).json()
    old_section = tree["classes"][0]["sections"][0]["id"]
    kid = await add_student(client, owner, setup.jaipur, secs["Class 7 A"]["id"])
    r = await client.post(
        f"{P}/enrolments",
        headers=owner,
        json={"student_id": kid["id"], "section_id": old_section, "joined_on": last["start_date"]},
    )
    assert r.status_code == 201, r.text
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        now = await current_enrolment(db, uuid.UUID(kid["id"]))
    assert now is not None
    assert str(now.section_id) == secs["Class 7 A"]["id"]
