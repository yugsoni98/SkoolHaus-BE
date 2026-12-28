from datetime import date, timedelta
from typing import Any

from httpx import AsyncClient

from tests.identity_helpers import bearer, token_for
from tests.people_helpers import add_student, school_year

T = "/api/v1/attendance"
A = "/api/v1/academic"


def today_ist() -> date:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def last_weekday(before: date | None = None, back: int = 0) -> date:
    """A recent Monday to Friday, `back` school days before today."""
    d = before or today_ist()
    found = -1
    while True:
        if d.weekday() < 5:
            found += 1
            if found == back:
                return d
        d -= timedelta(days=1)


async def att_school(client: AsyncClient, pupils: int = 5):  # type: ignore[no-untyped-def]
    """Jaipur with attendance on, Class 6 A holding `pupils` students and a class teacher."""
    setup, owner, year, secs = await school_year(client)
    r = await client.put(
        f"/api/v1/platform/schools/{setup.jaipur}/modules/attendance",
        headers=owner,
        json={"enabled": True},
    )
    assert r.status_code == 200, r.text
    owner = {**owner, "X-School-Id": str(setup.jaipur)}
    sec = secs["Class 6 A"]["id"]
    kids = [
        await add_student(
            client,
            owner,
            setup.jaipur,
            sec,
            f"Kid{n:02d}",
            "Verma",
            enrolment={"section_id": sec, "joined_on": year["start_date"]},
        )
        for n in range(pupils)
    ]
    from tests.access_helpers import make_member

    teacher = await make_member(setup, "class_teacher", "sections")
    r = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={"section_id": sec, "account_id": str(teacher), "kind": "class_teacher"},
    )
    assert r.status_code == 201, r.text
    th = bearer(await token_for(setup.org_id, teacher), setup.jaipur)
    return setup, owner, year, secs, sec, kids, th


async def mark(
    client: AsyncClient,
    h: dict[str, str],
    sec: str,
    on: date,
    marks: dict[str, str],
    version: int = 0,
    period: int = 0,
) -> Any:
    return await client.put(
        f"{T}/sections/{sec}/sheet",
        headers=h,
        json={
            "date": str(on),
            "period": period,
            "version": version,
            "marks": [{"student_id": k, "mark": v} for k, v in marks.items()],
        },
    )
