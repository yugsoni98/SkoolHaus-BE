"""Admitting an application for a child the school already has: link or create with a reason."""

from datetime import timedelta
from typing import Any

from httpx import AsyncClient

from app.core.clock import school_today
from tests.admissions_helpers import AD, open_cycle
from tests.identity_helpers import random_phone
from tests.people_helpers import P


async def _accepted(
    client: AsyncClient, owner: dict[str, str], cycle_id: str, phone: str, **child: Any
) -> dict[str, Any]:
    r = await client.post(
        f"{AD}/applications",
        headers=owner,
        json={
            "cycle_id": cycle_id,
            "grade_level": "1",
            "child": {
                "first_name": "Anya",
                "last_name": "Gupta",
                "birth_date": "2019-01-15",
                "gender": "female",
                **child,
            },
            "guardians": [{"relation": "mother", "first_name": "Ritu", "phone": phone}],
        },
    )
    assert r.status_code == 201, r.text
    app = r.json()
    for to in ("verified", "offered", "accepted"):
        moved = await client.post(
            f"{AD}/applications/{app['id']}/status", headers=owner, json={"to": to}
        )
        assert moved.status_code == 200, moved.text
    return app


async def test_an_application_for_a_pupil_who_left_links_to_their_record(
    client: AsyncClient,
) -> None:
    _setup, owner, year, secs, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    phone = random_phone()
    first = await _accepted(client, owner, cycle["id"], phone)
    done = await client.post(
        f"{AD}/applications/{first['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    sid = done.json()["student_id"]
    await client.post(
        f"{P}/students/{sid}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Moved to Delhi"},
    )
    # A new season's application for the same child, by the same mother.
    nxt = (
        await client.post(
            f"{AD}/cycles",
            headers=owner,
            json={
                "year_id": year["id"],
                "name": "Mid-year admissions",
                "opens_on": str(school_today() - timedelta(days=1)),
                "closes_on": year["end_date"],
            },
        )
    ).json()
    await client.patch(f"{AD}/cycles/{cycle['id']}", headers=owner, json={"status": "closed"})
    opened = await client.patch(f"{AD}/cycles/{nxt['id']}", headers=owner, json={"status": "open"})
    assert opened.status_code == 200, opened.text
    await client.put(
        f"{AD}/cycles/{nxt['id']}/seats",
        headers=owner,
        json={"seats": [{"grade_level": "1", "total_seats": 10}]},
    )
    second = await _accepted(client, owner, nxt["id"], phone)
    url = f"{AD}/applications/{second['id']}/enrol"
    body = {"section_id": secs["Class 1 B"]["id"]}
    dup = await client.post(url, headers=owner, json=body)
    assert dup.status_code == 409, dup.text
    assert dup.json()["error"]["code"] == "people.possible_duplicate"
    assert [m["student_id"] for m in dup.json()["error"]["details"]["matches"]] == [sid]
    linked = await client.post(url, headers=owner, json={**body, "link_student_id": sid})
    assert linked.status_code == 200, linked.text
    assert linked.json()["student_id"] == sid
    kid = (await client.get(f"{P}/students/{sid}", headers=owner)).json()
    assert (kid["status"], kid["enrolment"]["section_id"]) == ("enrolled", body["section_id"])
    links = (await client.get(f"{P}/students/{sid}/guardians", headers=owner)).json()["items"]
    assert len(links) == 1  # the mother is not added twice
    kids = (await client.get(f"{P}/students", headers=owner, params={"q": "anya"})).json()
    assert len(kids["items"]) == 1


async def test_a_new_record_anyway_needs_a_reason(client: AsyncClient) -> None:
    _setup, owner, _, secs, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    phone = random_phone()
    first = await _accepted(client, owner, cycle["id"], phone, pen="12345678901")
    done = await client.post(
        f"{AD}/applications/{first['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    sid = done.json()["student_id"]
    assert (await client.get(f"{P}/students/{sid}", headers=owner)).json()["pen"] == "12345678901"
    twin = await _accepted(client, owner, cycle["id"], phone)
    url = f"{AD}/applications/{twin['id']}/enrol"
    body = {"section_id": secs["Class 1 A"]["id"]}
    assert (await client.post(url, headers=owner, json=body)).status_code == 409
    same_cycle = await client.post(url, headers=owner, json={**body, "link_student_id": sid})
    assert same_cycle.json()["error"]["code"] == "admissions.already_admitted_in_cycle"
    made = await client.post(
        url, headers=owner, json={**body, "create_anyway_reason": "Twin sisters, both named Anya"}
    )
    assert made.status_code == 200, made.text
    assert made.json()["student_id"] != sid
