from datetime import date

from httpx import AsyncClient

from app.core.clock import school_today
from app.modules.people.leaving import date_in_words
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, add_student, school_year

A = "/api/v1/academic"


def test_dates_in_words() -> None:
    assert date_in_words(date(2014, 1, 15)) == "Fifteenth January Two thousand fourteen"
    assert date_in_words(date(2019, 3, 21)) == "Twenty-first March Two thousand nineteen"
    assert date_in_words(date(2012, 8, 2)) == "Second August Two thousand twelve"
    assert date_in_words(date(2010, 12, 30)) == "Thirtieth December Two thousand ten"


async def test_leaving_and_transfer_certificates(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    s = await add_student(
        client,
        owner,
        setup.jaipur,
        secs["Class 6 A"]["id"],
        "Kavya",
        "Iyer",
        birth_date="2014-01-15",
        gender="female",
    )
    await client.post(
        f"{P}/students/{s['id']}/guardians",
        headers=owner,
        json={
            "relation": "father",
            "guardian": {"first_name": "Mohan", "last_name": "Iyer", "phones": [random_phone()]},
        },
    )
    early = await client.post(
        f"{P}/students/{s['id']}/transfer-certificate", headers=owner, json={"dues_cleared": True}
    )
    assert early.json()["error"]["code"] == "people.tc_not_left"
    left = await client.post(
        f"{P}/students/{s['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Chennai"},
    )
    assert left.json()["status"] == "left"
    accountant = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "accountant", "schools", [setup.jaipur])
        )
    )
    dues = await client.post(
        f"{P}/students/{s['id']}/transfer-certificate",
        headers=accountant,
        json={"dues_cleared": False},
    )
    assert dues.json()["error"]["code"] == "people.tc_dues"
    tc = await client.post(
        f"{P}/students/{s['id']}/transfer-certificate",
        headers=accountant,
        json={"dues_cleared": True, "conduct": "Very good"},
    )
    assert tc.status_code == 201, tc.text
    t = tc.json()
    assert t["serial_number"] == f"TC/{school_today().year}/0001"
    assert t["fields"]["birth_date_in_words"] == "Fifteenth January Two thousand fourteen"
    assert t["fields"]["father_name"] == "Mohan Iyer"
    assert t["fields"]["last_class"] == "Class 6"
    assert t["fields"]["reason_for_leaving"] == "Family moved to Chennai"
    twice = await client.post(
        f"{P}/students/{s['id']}/transfer-certificate", headers=owner, json={"dues_cleared": True}
    )
    assert twice.json()["error"]["code"] == "people.tc_exists"
    dup = (
        await client.post(f"{P}/transfer-certificates/{t['id']}/duplicate", headers=owner)
    ).json()
    assert (dup["serial_number"], dup["copy"], dup["duplicate"]) == (t["serial_number"], 1, True)
    fixed = (
        await client.post(
            f"{P}/transfer-certificates/{t['id']}/cancel",
            headers=owner,
            json={"reason": "Mother's name was missing on the first one"},
        )
    ).json()
    assert fixed["cancelled"]["status"] == "cancelled"
    assert fixed["reissued"]["serial_number"] == f"TC/{school_today().year}/0002"
    assert fixed["reissued"]["reissue_of"] == t["id"]
    pdf = await client.get(f"{P}/transfer-certificates/{t['id']}/pdf", headers=owner)
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")
    assert b"Mohan Iyer" in pdf.content or b"Mohan" in pdf.content
    teacher = bearer(
        await token_for(setup.org_id, await make_member(setup, "class_teacher", "sections"))
    )
    assert (
        await client.post(
            f"{P}/students/{s['id']}/transfer-certificate",
            headers=teacher,
            json={"dues_cleared": True},
        )
    ).status_code == 403


async def test_end_of_year_promotion(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client, grades=("1", "2"))
    kids = {}
    for name, sec in (
        ("Asha", "Class 1 A"),
        ("Bala", "Class 1 B"),
        ("Chetan", "Class 1 A"),
        ("Dia", "Class 2 A"),
    ):
        kids[name] = await add_student(client, owner, setup.jaipur, secs[sec]["id"], name)
    nxt = (
        await client.post(
            f"{A}/years/{year['id']}/rollover", headers=owner, json={"dry_run": False}
        )
    ).json()["new_year_id"]
    url = f"{P}/years/{year['id']}/promote"
    choice = {
        "to_year_id": nxt,
        "detain": [kids["Chetan"]["enrolment"]["id"]],
        "leaving_class_ids": [secs["Class 2 A"]["class_id"]],  # this school ends at class 2
    }
    dry = (await client.post(url, headers=owner, json=choice)).json()
    assert dry["counts"] == {
        "promoted": 2,
        "detained": 1,
        "held_back": 0,
        "passed_out": 1,
        "already_done": 0,
        "finished": 0,
        "unplaced": 0,
    }
    assert dry["early"] is True  # the test year runs well past today
    refused = await client.post(url, headers=owner, json={**choice, "dry_run": False})
    assert refused.json()["error"]["code"] == "people.promote_early"
    real = (
        await client.post(
            url,
            headers=owner,
            json={**choice, "dry_run": False, "early_reason": "Board results came early"},
        )
    ).json()
    assert real["counts"] == dry["counts"]
    again = (
        await client.post(
            url,
            headers=owner,
            json={"to_year_id": nxt, "dry_run": False, "early_reason": "Checking it again"},
        )
    ).json()
    assert again["counts"]["already_done"] == 3  # Dia stays until the year ends
    new_tree = (await client.get(f"{A}/structure", headers=owner, params={"year_id": nxt})).json()
    names = {s["id"]: s["display_name"]["en"] for c in new_tree["classes"] for s in c["sections"]}
    asha = (
        await client.get(f"{P}/students", headers=owner, params={"year_id": nxt, "q": "asha"})
    ).json()["items"][0]
    assert names[asha["section_id"]] == "Class 2 A"
    bala = (
        await client.get(f"{P}/students", headers=owner, params={"year_id": nxt, "q": "bala"})
    ).json()["items"][0]
    assert names[bala["section_id"]] == "Class 2 B"  # same section letter
    chetan = (
        await client.get(f"{P}/students", headers=owner, params={"year_id": nxt, "q": "chetan"})
    ).json()["items"][0]
    assert names[chetan["section_id"]] == "Class 1 A"
    dia = (await client.get(f"{P}/students/{kids['Dia']['id']}", headers=owner)).json()
    assert dia["status"] == "enrolled"
