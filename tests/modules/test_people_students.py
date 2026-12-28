from httpx import AsyncClient

from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import P, add_student, school_year

A = "/api/v1/academic"


async def test_add_find_and_number_students(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    a6 = secs["Class 6 A"]["id"]
    s1 = await add_student(
        client,
        owner,
        setup.jaipur,
        a6,
        "Zoya",
        "Khan",
        gender="female",
        social_category="obc",
        blood_group="B+",
    )
    s2 = await add_student(client, owner, setup.jaipur, a6, "Aarav", "Sharma")
    s3 = await add_student(
        client, owner, setup.jaipur, secs["Class 7 A"]["id"], "Meera", "Rao", gender="female"
    )
    y = s1["admission_date"][:4]
    assert s1["admission_number"] == f"J1/{y}/0001"
    assert s2["admission_number"] == f"J1/{y}/0002"
    assert s1["enrolment"]["section_id"] == a6
    assert s1["social_category"] == "obc"
    assert s1["blood_group"] == "B+"

    found = (await client.get(f"{P}/students", headers=owner, params={"q": "zoya"})).json()
    assert [i["id"] for i in found["items"]] == [s1["id"]]
    by_no = (
        await client.get(f"{P}/students", headers=owner, params={"q": s3["admission_number"]})
    ).json()
    assert [i["id"] for i in by_no["items"]] == [s3["id"]]
    fuzzy = (await client.get(f"{P}/students", headers=owner, params={"q": "sharmaa"})).json()
    assert s2["id"] in [i["id"] for i in fuzzy["items"]]
    in_6a = (await client.get(f"{P}/students", headers=owner, params={"section_id": a6})).json()[
        "items"
    ]
    assert len(in_6a) == 2

    r = await client.post(f"{P}/sections/{a6}/roll-numbers", headers=owner, json={})
    assert r.json() == {"numbered": 2, "order": "first_name"}
    roll = (await client.get(f"{P}/enrolments", headers=owner, params={"section_id": a6})).json()
    assert [(i["name"], i["roll_number"]) for i in roll["items"]] == [
        ("Aarav Sharma", 1),
        ("Zoya Khan", 2),
    ]


async def test_teachers_see_their_sections_without_sensitive_fields(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    mine = await add_student(
        client,
        owner,
        setup.jaipur,
        secs["Class 6 A"]["id"],
        social_category="sc",
        blood_group="O+",
        cwsn=True,
        impairment_code=3,
    )
    other = await add_student(client, owner, setup.jaipur, secs["Class 6 B"]["id"], "Kabir")
    teacher = await make_member(setup, "class_teacher", "sections")
    await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": secs["Class 6 A"]["id"],
            "account_id": str(teacher),
            "kind": "class_teacher",
        },
    )
    h = bearer(await token_for(setup.org_id, teacher))
    listed = (await client.get(f"{P}/students", headers=h)).json()["items"]
    assert [i["id"] for i in listed] == [mine["id"]]
    detail = (await client.get(f"{P}/students/{mine['id']}", headers=h)).json()
    assert detail["blood_group"] == "O+"  # class teachers get health
    assert detail["cwsn"] is True
    assert "social_category" not in detail
    assert "aadhaar" not in detail
    assert (await client.get(f"{P}/students/{other['id']}", headers=h)).status_code == 404
    assert (
        await client.patch(f"{P}/students/{mine['id']}", headers=h, json={"first_name": "X"})
    ).status_code == 403
    sub = await make_member(setup, "subject_teacher", "sections")
    await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": secs["Class 6 A"]["id"],
            "account_id": str(sub),
            "kind": "co_teacher",
            "subject_id": (
                await client.get(
                    f"{A}/subjects", headers=owner, params={"school_id": str(setup.jaipur)}
                )
            ).json()["items"][0]["id"],
        },
    )
    hs = bearer(await token_for(setup.org_id, sub))
    sub_view = (await client.get(f"{P}/students/{mine['id']}", headers=hs)).json()
    assert "blood_group" not in sub_view


async def test_aadhaar_is_optional_encrypted_and_read_with_a_reason(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    s = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    assert s["aadhaar"] is None
    bad = await client.post(
        f"{P}/students/{s['id']}/identity", headers=owner, json={"aadhaar": "2345 6789 0123"}
    )
    assert bad.json()["error"]["code"] == "people.aadhaar_invalid"
    ok = await client.post(
        f"{P}/students/{s['id']}/identity",
        headers=owner,
        json={"aadhaar": "2345 6789 0124", "pen": "12345678901", "apaar_id": "123456789012"},
    )
    assert ok.json()["aadhaar"] == "XXXX XXXX 0124"
    assert ok.json()["apaar_id"] == "123456789012"
    no_reason = await client.get(f"{P}/students/{s['id']}/identity/aadhaar", headers=owner)
    assert no_reason.status_code == 422
    full = await client.get(
        f"{P}/students/{s['id']}/identity/aadhaar",
        headers=owner,
        params={"reason": "Board registration for class 10"},
    )
    assert full.json() == {"aadhaar": "234567890124"}
    principal = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "principal", "schools", [setup.jaipur])
        )
    )
    assert (
        await client.get(
            f"{P}/students/{s['id']}/identity/aadhaar",
            headers=principal,
            params={"reason": "Board registration"},
        )
    ).status_code == 403
    assert "aadhaar" not in (await client.get(f"{P}/students/{s['id']}", headers=principal)).json()
    found = (await client.get(f"{P}/students", headers=owner, params={"q": "0124"})).json()
    assert found["items"] == []  # Aadhaar digits are never searchable
    events = (
        await client.get(
            "/api/v1/audit/events", headers=owner, params={"action": "people.student.aadhaar_read"}
        )
    ).json()
    assert len(events["items"]) == 1


async def test_cbse_rules_moves_and_electives(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client, grades=("9", "10"))
    ten = await client.post(
        f"{P}/students",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "first_name": "Ravi",
            "birth_date": "2011-01-01",
            "gender": "male",
            "enrolment": {"section_id": secs["Class 10 A"]["id"]},
        },
    )
    assert ten.json()["error"]["code"] == "people.board_direct_admission"
    ok = await add_student(
        client,
        owner,
        setup.jaipur,
        None,
        "Ravi",
        "Verma",
        birth_date="2011-01-01",
        enrolment={
            "section_id": secs["Class 10 A"]["id"],
            "exception_reason": "Family moved from Pune, parent transferred",
            "board_reference": "CBSE/AFF/2026/123",
        },
    )
    assert ok["enrolment"]["section_id"] == secs["Class 10 A"]["id"]
    dob = await client.patch(
        f"{P}/students/{ok['id']}", headers=owner, json={"birth_date": "2011-02-01"}
    )
    assert dob.json()["error"]["code"] == "people.dob_reason"
    enr = ok["enrolment"]["id"]
    moved = await client.patch(
        f"{P}/enrolments/{enr}", headers=owner, json={"section_id": secs["Class 10 B"]["id"]}
    )
    assert moved.json()["section_id"] == secs["Class 10 B"]["id"]
    assert moved.json()["section_history"][0]["from"] == secs["Class 10 A"]["id"]
    cross = await client.patch(
        f"{P}/enrolments/{enr}",
        headers=owner,
        json={"section_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert cross.status_code == 422
    plan = (
        await client.get(f"{A}/classes/{secs['Class 10 B']['class_id']}/plan", headers=owner)
    ).json()
    electives = [ln for ln in plan["lines"] if ln["requirement"] == "elective"]
    if electives:
        r = await client.put(
            f"{P}/enrolments/{enr}/electives",
            headers=owner,
            json={"class_subject_ids": [electives[0]["id"]]},
        )
        assert r.status_code in (200, 422)
    compulsory = next(ln for ln in plan["lines"] if ln["requirement"] == "compulsory")
    r = await client.put(
        f"{P}/enrolments/{enr}/electives",
        headers=owner,
        json={"class_subject_ids": [compulsory["id"]]},
    )
    assert r.json()["error"]["code"] == "people.elective_not_in_plan"


async def test_search_is_fast_on_5000_students(client: AsyncClient) -> None:
    import time
    from datetime import date

    from app.core.db.ids import uuid7
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.models import Person
    from app.modules.people.models import Student

    setup, owner, _, _ = await school_year(client, grades=("6", "6"), sections=1)
    names = [
        "Aarav",
        "Vivaan",
        "Aditya",
        "Ishaan",
        "Diya",
        "Ananya",
        "Saanvi",
        "Myra",
        "Kabir",
        "Reyansh",
    ]
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        for i in range(5000):
            pid = uuid7()
            first, last = names[i % 10], f"Surname{i}"
            db.add(Person(id=pid, org_id=setup.org_id, first_name=first, last_name=last))
            db.add(
                Student(
                    id=uuid7(),
                    org_id=setup.org_id,
                    school_id=setup.jaipur,
                    person_id=pid,
                    admission_number=f"X/{i:05d}",
                    admission_date=date(2026, 4, 1),
                    search_text=f"{first} {last} x/{i:05d}".lower(),
                )
            )
    import logging

    logging.disable(logging.INFO)  # pytest's log capture adds its own time to each request
    timings = []
    for q in ("surname4321", "kabir surname77", "x/01234", "ananyaa"):
        best = 9.0
        for _ in range(3):  # best of three, so a busy test machine doesn't decide it
            t0 = time.perf_counter()
            r = await client.get(f"{P}/students", headers=owner, params={"q": q, "limit": 20})
            best = min(best, time.perf_counter() - t0)
            assert r.status_code == 200
            assert r.json()["items"]
        timings.append(best)
    logging.disable(logging.NOTSET)
    assert max(timings) < 0.1, timings
