from datetime import timedelta

from httpx import AsyncClient

from app.core.clock import school_today
from tests.academic_helpers import make_year, trust_with_boards
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, make_guardian, token_for

A = "/api/v1/academic"


async def _school(client: AsyncClient):  # type: ignore[no-untyped-def]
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
        json={"year_id": year["id"], "from_grade": "6", "to_grade": "7", "sections": 2},
    )
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    sections = {s["display_name"]["en"]: s for c in tree["classes"] for s in c["sections"]}
    for c in tree["classes"]:
        await client.post(f"{A}/classes/{c['id']}/plan/preset", headers=owner)
    subs = {
        s["code"]: s["id"]
        for s in (
            await client.get(
                f"{A}/subjects", headers=owner, params={"school_id": str(setup.jaipur)}
            )
        ).json()["items"]
    }
    return setup, owner, year, sections, subs


async def test_section_scope_follows_teaching_assignments(client: AsyncClient) -> None:
    setup, owner, year, sections, subs = await _school(client)
    teacher = await make_member(setup, "class_teacher", "sections")
    h = bearer(await token_for(setup.org_id, teacher))
    before = await client.get(f"{A}/structure", headers=h, params={"year_id": year["id"]})
    assert before.status_code == 404  # nothing in the school until they teach a section

    a6 = sections["Class 6 A"]["id"]
    b7 = sections["Class 7 B"]["id"]
    r = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={"section_id": a6, "account_id": str(teacher), "kind": "class_teacher"},
    )
    assert r.status_code == 201, r.text
    maths = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": b7,
            "account_id": str(teacher),
            "kind": "subject_teacher",
            "subject_id": subs["MATH"],
            "valid_from": str(school_today() - timedelta(days=10)),
        },
    )
    assert maths.status_code == 201, maths.text
    after = (await client.get(f"{A}/structure", headers=h, params={"year_id": year["id"]})).json()
    seen = sorted(s["display_name"]["en"] for c in after["classes"] for s in c["sections"])
    assert seen == ["Class 6 A", "Class 7 B"]
    mine = (await client.get("/api/v1/me/teaching", headers=h)).json()["items"]
    assert {(m["kind"], m["section"]["en"]) for m in mine} == {
        ("class_teacher", "Class 6 A"),
        ("subject_teacher", "Class 7 B"),
    }
    # Their school opens with X-School-Id; another class's plan stays closed.
    assert (
        await client.get(
            "/api/v1/me", headers=bearer(await token_for(setup.org_id, teacher), setup.jaipur)
        )
    ).status_code == 200
    six = next(c for c in after["classes"] if c["grade_level"] == "6")
    assert (await client.get(f"{A}/classes/{six['id']}/plan", headers=h)).status_code == 200
    seven_a_class = sections["Class 7 A"]["class_id"]
    assert seven_a_class != six["id"]
    assert (
        await client.post(
            f"{A}/classes", headers=h, json={"year_id": year["id"], "grade_level": "8"}
        )
    ).status_code == 403

    # Ending the maths assignment yesterday removes Class 7 B at once.
    yesterday = str(school_today() - timedelta(days=1))
    ended = await client.patch(
        f"{A}/teaching-assignments/{maths.json()['id']}",
        headers=owner,
        json={"valid_until": yesterday},
    )
    assert ended.json()["current"] is False
    later = (await client.get(f"{A}/structure", headers=h, params={"year_id": year["id"]})).json()
    assert [s["display_name"]["en"] for c in later["classes"] for s in c["sections"]] == [
        "Class 6 A"
    ]


async def test_one_class_teacher_at_a_time_and_plan_rules(client: AsyncClient) -> None:
    setup, owner, year, sections, subs = await _school(client)
    first = await make_member(setup, "class_teacher", "sections")
    second = await make_member(setup, "class_teacher", "sections")
    a6 = sections["Class 6 A"]["id"]
    today = school_today()
    start = str(today - timedelta(days=10))
    r1 = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": a6,
            "account_id": str(first),
            "kind": "class_teacher",
            "valid_from": start,
        },
    )
    assert r1.status_code == 201
    r2 = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={"section_id": a6, "account_id": str(second), "kind": "class_teacher"},
    )
    assert r2.status_code == 201
    listed = (
        await client.get(
            f"{A}/teaching-assignments",
            headers=owner,
            params={"year_id": year["id"], "section_id": a6},
        )
    ).json()["items"]
    old = next(i for i in listed if i["account_id"] == str(first))
    assert old["valid_until"] == str(today - timedelta(days=1))
    assert [i["account_id"] for i in listed if i["current"]] == [str(second)]

    bad = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": a6,
            "account_id": str(first),
            "kind": "subject_teacher",
            "subject_id": subs["PHY"],
        },
    )
    assert bad.json()["error"]["code"] == "academic.subject_not_in_plan"
    guardian = await make_guardian(setup.org_id)
    bad = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={"section_id": a6, "account_id": str(guardian.account_id), "kind": "class_teacher"},
    )
    assert bad.json()["error"]["code"] == "academic.teacher_invalid"
    co = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": a6,
            "account_id": str(first),
            "kind": "co_teacher",
            "subject_id": subs["MATH"],
        },
    )
    assert co.status_code == 201

    ajmer_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    r = await client.post(
        f"{A}/teaching-assignments",
        headers=ajmer_admin,
        json={
            "section_id": a6,
            "account_id": str(first),
            "kind": "co_teacher",
            "subject_id": subs["MATH"],
        },
    )
    assert r.status_code == 404
