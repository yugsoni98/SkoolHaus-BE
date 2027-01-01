from datetime import timedelta
from typing import Any

from httpx import AsyncClient

from app.core.clock import school_today
from tests.academic_helpers import make_year, trust_with_boards

A = "/api/v1/academic"
P = "/api/v1/people"


async def school_year(client: AsyncClient, grades: tuple[str, str] = ("6", "7"), sections: int = 2):  # type: ignore[no-untyped-def]
    """Jaipur (CBSE) with an active year that includes today, classes, sections and plans."""
    setup, owner = await trust_with_boards(client)
    start = school_today().replace(day=1) - timedelta(days=60)
    year = await make_year(
        client,
        owner,
        setup.jaipur,
        start=start,
        end_date=str(start + timedelta(days=330)),
        board="cbse",
        early_start_reason="Test year that includes today",
    )
    await client.post(f"{A}/years/{year['id']}/activate", headers=owner)
    await client.post(f"{A}/subjects/preset", headers=owner, json={"school_id": str(setup.jaipur)})
    await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={
            "year_id": year["id"],
            "from_grade": grades[0],
            "to_grade": grades[1],
            "sections": sections,
        },
    )
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    secs = {s["display_name"]["en"]: s for c in tree["classes"] for s in c["sections"]}
    for c in tree["classes"]:
        if c["grade_level"] not in ("11", "12"):
            await client.post(f"{A}/classes/{c['id']}/plan/preset", headers=owner)
    return setup, owner, year, secs


async def add_student(
    client: AsyncClient,
    h: dict[str, str],
    school: object,
    section: str | None,
    first: str = "Aarav",
    last: str = "Sharma",
    **kw: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "school_id": str(school),
        "first_name": first,
        "last_name": last,
        "birth_date": "2014-05-10",
        "gender": "male",
        **kw,
    }
    if section:
        body.setdefault("enrolment", {"section_id": section})
    r = await client.post(f"{P}/students", headers=h, json=body)
    assert r.status_code == 201, r.text
    return r.json()
