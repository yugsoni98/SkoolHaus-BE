"""One child's path through B3, by the people who'd do each step: admission officer, class
teacher, parent, principal and accountant."""

import uuid

import pytest
from httpx import AsyncClient

from app.core.clock import school_today
from app.modules.identity.normalise import normalise_phone
from app.modules.identity.otp import fake_inbox
from tests.access_helpers import make_member
from tests.admissions_helpers import AD
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, school_year

A = "/api/v1/academic"


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


async def test_from_enquiry_to_transfer_certificate(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client, grades=("1", "2"))
    officer = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "admission_officer", "schools", [setup.jaipur])
        )
    )
    cycle = (
        await client.post(
            f"{AD}/cycles",
            headers=officer,
            json={
                "year_id": year["id"],
                "name": "Class 1 admissions",
                "opens_on": year["start_date"],
                "closes_on": year["end_date"],
            },
        )
    ).json()
    await client.patch(f"{AD}/cycles/{cycle['id']}", headers=officer, json={"status": "open"})
    seats = await client.put(
        f"{AD}/cycles/{cycle['id']}/seats",
        headers=officer,
        json={"seats": [{"grade_level": "1", "total_seats": 4}]},
    )
    assert seats.json()["items"][0]["rte_seats"] == 1

    # A parent applies online for an RTE seat.
    phone = random_phone()
    base = f"/api/v1/public/admissions/{setup.org_id}/{setup.jaipur}"
    cid = (await client.post(f"{base}/otp", json={"phone": phone})).json()["challenge_id"]
    code = fake_inbox()[normalise_phone(phone)][-1]
    sent = await client.post(
        f"{base}/applications",
        json={
            "cycle_id": cycle["id"],
            "grade_level": "1",
            "pool": "rte",
            "challenge_id": cid,
            "code": code,
            "child": {
                "first_name": "Meher",
                "last_name": "Singh",
                "birth_date": "2019-02-10",
                "gender": "female",
                "previous_status": "anganwadi",
            },
            "guardians": [
                {
                    "relation": "mother",
                    "first_name": "Harleen",
                    "last_name": "Singh",
                    "phone": phone,
                }
            ],
        },
    )
    assert sent.status_code == 201, sent.text
    app = (
        await client.get(f"{AD}/applications", headers=officer, params={"cycle_id": cycle["id"]})
    ).json()["items"][0]
    await client.post(
        f"{AD}/applications/{app['id']}/status", headers=officer, json={"to": "verified"}
    )
    drawn = await client.post(
        f"{AD}/cycles/{cycle['id']}/draw", headers=officer, json={"grade_level": "1", "pool": "rte"}
    )
    assert drawn.status_code == 201
    await client.post(
        f"{AD}/applications/{app['id']}/status", headers=officer, json={"to": "accepted"}
    )
    done = (
        await client.post(
            f"{AD}/applications/{app['id']}/enrol",
            headers=officer,
            json={"section_id": secs["Class 1 A"]["id"]},
        )
    ).json()
    sid = done["student_id"]

    # The class teacher sees her; the parent signs in and sees only her own child.
    teacher = await make_member(setup, "class_teacher", "sections")
    await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": secs["Class 1 A"]["id"],
            "account_id": str(teacher),
            "kind": "class_teacher",
        },
    )
    th = bearer(await token_for(setup.org_id, teacher))
    assert [s["id"] for s in (await client.get(f"{P}/students", headers=th)).json()["items"]] == [
        sid
    ]
    mother = (await client.get(f"{P}/students/{sid}/guardians", headers=officer)).json()["items"][0]
    acct = (await client.post(f"{P}/guardians/{mother['id']}/invite", headers=officer)).json()
    ph = bearer(await token_for(setup.org_id, uuid.UUID(acct["account_id"])))
    kids = (await client.get("/api/v1/me/children", headers=ph)).json()["items"]
    assert [k["name"] for k in kids] == ["Meher Singh"]
    assert (
        await client.get(f"{A}/calendar/days", headers=ph, params={"year_id": year["id"]})
    ).status_code == 200

    # The year ends: roll over, promote, then the family moves and asks for a TC.
    nxt = (
        await client.post(
            f"{A}/years/{year['id']}/rollover", headers=owner, json={"dry_run": False}
        )
    ).json()["new_year_id"]
    principal = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "principal", "schools", [setup.jaipur])
        )
    )
    promoted = (
        await client.post(
            f"{P}/years/{year['id']}/promote",
            headers=principal,
            json={
                "to_year_id": nxt,
                "dry_run": False,
                "early_reason": "The test year runs past today",
            },
        )
    ).json()
    assert promoted["counts"]["promoted"] == 1
    moved = (await client.get(f"{P}/students", headers=owner, params={"year_id": nxt})).json()[
        "items"
    ]
    assert moved[0]["rte"] is True  # the RTE seat goes with her
    await client.post(
        f"{P}/students/{sid}/leave",
        headers=officer,
        json={"on": str(school_today()), "reason": "Family moved to Ludhiana"},
    )
    accountant = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "accountant", "schools", [setup.jaipur])
        )
    )
    tc = (
        await client.post(
            f"{P}/students/{sid}/transfer-certificate",
            headers=accountant,
            json={"dues_cleared": True},
        )
    ).json()
    assert tc["fields"]["mother_name"] == "Harleen Singh"
    assert tc["fields"]["first_admitted_class"] == "Class 1"
    events = (
        await client.get(
            "/api/v1/audit/events", headers=owner, params={"action": "admissions.draw.run"}
        )
    ).json()["items"]
    assert len(events) == 1
