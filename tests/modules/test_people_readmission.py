"""A pupil who left can be admitted again on their own record, and an admission that looks
like a pupil on record is stopped until staff link it or give a reason."""

import uuid
from datetime import date, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text

from app.core.clock import school_today
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from tests.academic_helpers import make_year
from tests.identity_helpers import random_phone
from tests.people_helpers import A, P, add_student, school_year


async def _audit(org_id: uuid.UUID, action: str) -> list[dict[str, Any]]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        rows = await db.execute(
            text("SELECT * FROM audit_event WHERE action = :a ORDER BY seq"), {"a": action}
        )
        return [dict(r) for r in rows.mappings()]


async def _with_parent(client: AsyncClient, owner: dict[str, str], sid: str, phone: str) -> None:
    r = await client.post(
        f"{P}/students/{sid}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "is_primary": True,
            "guardian": {"first_name": "Ritu", "last_name": "Sharma", "phones": [phone]},
        },
    )
    assert r.status_code == 201, r.text


def _again(setup: Any, section_id: str, **kw: Any) -> dict[str, Any]:
    return {
        "school_id": str(setup.jaipur),
        "first_name": "Aarav",
        "last_name": "Sharma",
        "birth_date": "2014-05-10",
        "gender": "male",
        "enrolment": {"section_id": section_id},
        **kw,
    }


async def test_a_pupil_who_left_is_found_and_admitted_again(client: AsyncClient) -> None:
    setup, owner, _year, secs = await school_year(client)
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    phone = random_phone()
    await _with_parent(client, owner, kid["id"], phone)
    left = await client.post(
        f"{P}/students/{kid['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Pune"},
    )
    assert left.json()["status"] == "left"

    # Typing the child in again finds them by name, birth date and the mother's phone.
    check = {"phones": [phone]}
    dup = await client.post(
        f"{P}/students",
        headers=owner,
        json=_again(setup, secs["Class 6 B"]["id"], existing_check=check),
    )
    assert dup.status_code == 409, dup.text
    err = dup.json()["error"]
    assert err["code"] == "people.possible_duplicate"
    [match] = err["details"]["matches"]
    assert (match["student_id"], match["status"]) == (kid["id"], "left")
    assert match["reasons"] == ["name_birth_phone"]
    assert match["last_class"] == "Class 6"
    found = await client.post(
        f"{P}/students/matches",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "first_name": "aarav",
            "last_name": "SHARMA",
            "birth_date": "2014-05-10",
            "phones": [phone],
        },
    )
    assert [m["student_id"] for m in found.json()["items"]] == [kid["id"]]

    # Linking admits them again on their own record: same number, this year's place reopened
    # in the new section.
    back = await client.post(
        f"{P}/students/{kid['id']}/readmit",
        headers=owner,
        json={"enrolment": {"section_id": secs["Class 6 B"]["id"]}, "reason": "Family is back"},
    )
    assert back.status_code == 200, back.text
    data = back.json()
    assert (data["id"], data["status"], data["left_on"]) == (kid["id"], "enrolled", None)
    assert data["admission_number"] == kid["admission_number"]
    assert data["enrolment"]["section_id"] == secs["Class 6 B"]["id"]
    assert data["enrolment"]["status"] == "active"
    assert data["enrolment"]["section_history"][-1]["back"] == str(school_today())
    [row] = await _audit(setup.org_id, "people.student.readmitted")
    assert row["changes"]["before"]["status"] == "left"
    assert row["changes"]["reason"] == "Family is back"
    again = await client.post(
        f"{P}/students/{kid['id']}/readmit",
        headers=owner,
        json={"enrolment": {"section_id": secs["Class 6 A"]["id"]}},
    )
    assert again.json()["error"]["code"] == "people.already_placed"


async def test_creating_anyway_needs_a_reason_that_is_kept(client: AsyncClient) -> None:
    setup, owner, _year, secs = await school_year(client)
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    await client.post(
        f"{P}/students/{kid['id']}/identity", headers=owner, json={"pen": "12345678901"}
    )
    body = _again(setup, secs["Class 6 B"]["id"], first_name="Kabir")
    body["existing_check"] = {"pen": "12345678901"}
    dup = await client.post(f"{P}/students", headers=owner, json=body)
    assert dup.json()["error"]["details"]["matches"][0]["reasons"] == ["pen"]
    made = await client.post(
        f"{P}/students",
        headers=owner,
        json={**body, "create_anyway_reason": "A different child; the old PEN was mistyped"},
    )
    assert made.status_code == 201, made.text
    assert made.json()["id"] != kid["id"]
    [row] = await _audit(setup.org_id, "people.student.duplicate_created")
    assert row["changes"]["matched_students"] == [kid["id"]]
    assert row["target_id"] == made.json()["id"]
    # Nothing in common but the name and birth date is no match.
    other = _again(setup, secs["Class 6 B"]["id"], existing_check={"phones": [random_phone()]})
    assert (await client.post(f"{P}/students", headers=owner, json=other)).status_code == 201


async def test_readmission_in_a_later_year_keeps_the_old_place(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client)
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    await client.post(
        f"{P}/students/{kid['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Moved away", "kind": "relocation"},
    )
    start = date.fromisoformat(str(year["end_date"])) + timedelta(days=1)
    nxt = await make_year(client, owner, setup.jaipur, start=start, board="cbse")
    await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": nxt["id"], "from_grade": "7", "to_grade": "7", "sections": 1},
    )
    tree = (await client.get(f"{A}/structure", headers=owner, params={"year_id": nxt["id"]})).json()
    seventh = tree["classes"][0]["sections"][0]["id"]
    r = await client.post(
        f"{P}/students/{kid['id']}/readmit",
        headers=owner,
        json={"enrolment": {"section_id": seventh}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "enrolled"
    old = (
        await client.get(
            f"{P}/enrolments", headers=owner, params={"section_id": secs["Class 6 A"]["id"]}
        )
    ).json()["items"]
    assert [(e["student_id"], e["status"]) for e in old] == [(kid["id"], "left")]
