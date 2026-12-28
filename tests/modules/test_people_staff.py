from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import P, school_year

A = "/api/v1/academic"


async def test_staff_profiles_checks_and_safety_list(client: AsyncClient) -> None:
    setup, owner, _, _ = await school_year(client)
    t1 = await make_member(setup, "class_teacher", "sections")
    t2 = await make_member(setup, "subject_teacher", "sections")
    r = await client.post(
        f"{P}/staff",
        headers=owner,
        json={
            "account_id": str(t1),
            "designation": "TGT Mathematics",
            "department": "Mathematics",
            "main_school_id": str(setup.jaipur),
            "joined_on": "2024-07-01",
            "qualifications": [{"degree": "B.Ed.", "year": 2020}],
            "can_teach": ["MATH"],
        },
    )
    assert r.status_code == 201, r.text
    p1 = r.json()
    assert p1["employee_code"] == "J1-E0001"
    p2 = (
        await client.post(
            f"{P}/staff",
            headers=owner,
            json={
                "account_id": str(t2),
                "designation": "PRT",
                "main_school_id": str(setup.jaipur),
                "joined_on": "2025-04-01",
                "employment_type": "contract",
            },
        )
    ).json()
    again = await client.post(
        f"{P}/staff",
        headers=owner,
        json={
            "account_id": str(t2),
            "designation": "PRT",
            "main_school_id": str(setup.jaipur),
            "joined_on": "2025-04-01",
        },
    )
    assert again.json()["error"]["code"] == "people.staff_exists"
    from tests.identity_helpers import make_guardian

    parent = await make_guardian(setup.org_id)
    not_staff = await client.post(
        f"{P}/staff",
        headers=owner,
        json={
            "account_id": str(parent.account_id),
            "designation": "Parent",
            "main_school_id": str(setup.jaipur),
            "joined_on": "2024-01-01",
        },
    )
    assert not_staff.json()["error"]["code"] == "people.not_staff"

    for kind in ("police_verification", "psychometric"):
        await client.post(
            f"{P}/staff/{p1['id']}/checks",
            headers=owner,
            json={"kind": kind, "done_on": "2024-06-20", "result": "clear", "reference": "PV/123"},
        )
    await client.post(
        f"{P}/staff/{p2['id']}/checks",
        headers=owner,
        json={
            "kind": "police_verification",
            "done_on": "2023-01-01",
            "valid_until": "2024-01-01",
            "result": "clear",
        },
    )
    lst = (
        await client.get(
            f"{P}/staff/safety-list", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    p2_row = next(i for i in lst if i["staff_id"] == p2["id"])
    assert p2_row["checks"] == {"police_verification": "expired", "psychometric": "missing"}
    assert p1["id"] not in [i["staff_id"] for i in lst]

    desk = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "front_desk", "schools", [setup.jaipur])
        )
    )
    assert (await client.get(f"{P}/staff/{p1['id']}/checks", headers=desk)).status_code == 403
    principal = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "principal", "schools", [setup.jaipur])
        )
    )
    assert (
        len((await client.get(f"{P}/staff/{p1['id']}/checks", headers=principal)).json()["items"])
        == 2
    )
    ajmer = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    assert (await client.get(f"{P}/staff/{p1['id']}", headers=ajmer)).status_code == 404
    listed = (
        await client.get(f"{P}/staff", headers=owner, params={"department": "Mathematics"})
    ).json()["items"]
    assert [s["id"] for s in listed] == [p1["id"]]


async def test_staff_leaving_ends_assignments_and_access(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client)
    t = await make_member(setup, "class_teacher", "sections")
    prof = (
        await client.post(
            f"{P}/staff",
            headers=owner,
            json={
                "account_id": str(t),
                "designation": "TGT",
                "main_school_id": str(setup.jaipur),
                "joined_on": "2024-07-01",
            },
        )
    ).json()
    await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": secs["Class 6 A"]["id"],
            "account_id": str(t),
            "kind": "class_teacher",
            "valid_from": str(date.today() - timedelta(days=5)),
        },
    )
    h = bearer(await token_for(setup.org_id, t))
    assert (await client.get("/api/v1/me/teaching", headers=h)).json()["items"]
    r = await client.post(
        f"{P}/staff/{prof['id']}/leave",
        headers=owner,
        json={"on": str(date.today()), "reason": "Resigned"},
    )
    assert r.json()["status"] == "left"
    assert (await client.get("/api/v1/me", headers=h)).status_code == 401
    assignments = (
        await client.get(
            f"{A}/teaching-assignments",
            headers=owner,
            params={"year_id": year["id"], "account_id": str(t)},
        )
    ).json()["items"]
    assert assignments[0]["valid_until"] == str(date.today())


@pytest.mark.usefixtures("app")
async def test_future_leaving_date_is_met_by_the_hourly_job(client: AsyncClient) -> None:
    from app.core.config import get_settings
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.people.models import StaffProfile
    from app.modules.people.staff import end_leavers

    setup, owner, _, _ = await school_year(client)
    t = await make_member(setup, "class_teacher", "sections")
    prof = (
        await client.post(
            f"{P}/staff",
            headers=owner,
            json={
                "account_id": str(t),
                "designation": "TGT",
                "main_school_id": str(setup.jaipur),
                "joined_on": "2024-07-01",
            },
        )
    ).json()
    r = await client.post(
        f"{P}/staff/{prof['id']}/leave",
        headers=owner,
        json={"on": str(date.today() + timedelta(days=10)), "reason": "Moving city"},
    )
    assert r.json()["status"] == "leaving"
    h = bearer(await token_for(setup.org_id, t))
    assert (await client.get("/api/v1/me", headers=h)).status_code == 200
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        row = await db.get(StaffProfile, __import__("uuid").UUID(prof["id"]))
        assert row is not None
        row.left_on = date.today()
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        assert await end_leavers(async_sessionmaker(engine, expire_on_commit=False)) >= 1
    finally:
        await engine.dispose()
    assert (await client.get("/api/v1/me", headers=h)).status_code == 401
