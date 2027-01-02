"""Edge cases found by the QA suite's edge phase (Q8): things done several times at once,
names of only spaces, an empty sheet, a concession after the pupil has paid."""

import asyncio

from httpx import AsyncClient

from tests.fees_helpers import F, fee_school, kid, staff
from tests.people_helpers import P, add_student, school_year


async def _billed(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    r = await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    assert r.status_code == 200, r.text
    return setup, owner, year, a


async def _account(client: AsyncClient, h: dict[str, str], sid: str) -> dict:  # type: ignore[type-arg]
    return (await client.get(f"{F}/students/{sid}/account", headers=h)).json()


async def test_a_cheque_cleared_six_times_at_once_counts_once(client: AsyncClient) -> None:
    _setup, owner, _year, a = await _billed(client)
    before = (await _account(client, owner, a["id"]))["balance"]
    cheque = await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": a["id"], "amount": 100_000, "method": "cheque", "reference": "000990"},
    )
    pid = cheque.json()["id"]
    answers = await asyncio.gather(
        *[client.post(f"{F}/payments/{pid}/clear", headers=owner, json={}) for _ in range(6)]
    )
    codes = sorted(r.status_code for r in answers)
    assert codes == [200, 409, 409, 409, 409, 409], [r.text for r in answers]
    assert (await _account(client, owner, a["id"]))["balance"] == before - 100_000


async def test_generate_pressed_six_times_at_once_bills_once_without_errors(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    answers = await asyncio.gather(
        *[
            client.post(
                f"{F}/invoices/generate",
                headers=owner,
                params={"year_id": year["id"], "dry_run": "false"},
            )
            for _ in range(6)
        ]
    )
    assert all(r.status_code == 200 for r in answers), [r.text for r in answers]
    invoices = (await _account(client, owner, a["id"]))["invoices"]
    assert len(invoices) == len({i["due_on"] for i in invoices})


async def test_names_of_only_spaces_or_a_null_character_are_refused(client: AsyncClient) -> None:
    setup, owner, _year, secs = await school_year(client)
    section = secs["Class 6 A"]["id"]
    for first in ("   ", "\t\n", "Asha\u0000"):
        r = await client.post(
            f"{P}/students",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "first_name": first,
                "birth_date": "2014-05-01",
                "gender": "female",
                "enrolment": {"section_id": section},
            },
        )
        assert r.status_code == 422, (repr(first), r.text)
    kid_ = await add_student(client, owner, setup.jaipur, section, "  Asha\t Rani ")
    got = (await client.get(f"{P}/students/{kid_['id']}", headers=owner)).json()
    assert got["first_name"] == "Asha Rani"


async def test_a_sheet_with_headings_and_no_pupils_says_so(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client)
    sheet = "admission_number,first_name,last_name,birth_date,gender,class,section\n\n,,,,,,\n"
    r = await client.post(
        f"{P}/import", headers=owner, params={"year_id": year["id"]}, content=sheet
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "people.import_empty"


async def test_a_concession_after_paying_in_full_becomes_credit(client: AsyncClient) -> None:
    setup, owner, year, a = await _billed(client)
    desk = await staff(setup, "accountant")
    due = (await _account(client, owner, a["id"]))["balance"]
    r = await client.post(
        f"{F}/payments",
        headers=desk,
        json={"student_id": a["id"], "amount": due, "method": "cash"},
    )
    assert r.status_code == 201, r.text
    assert (await _account(client, owner, a["id"]))["balance"] == 0
    c = await client.post(
        f"{F}/concessions",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "STAFF",
            "name": "Staff ward",
            "kind": "percent",
            "value": 10,
            "head_kinds": ["tuition"],
            "needs_approval": False,
        },
    )
    assert c.status_code == 201, c.text
    g = await client.post(
        f"{F}/student-concessions",
        headers=owner,
        json={
            "student_id": a["id"],
            "concession_id": c.json()["id"],
            "year_id": year["id"],
            "reason": "Mother joined the staff",
        },
    )
    assert g.status_code == 201, g.text
    acc = await _account(client, owner, a["id"])
    off = sum(i["concession"] for i in acc["invoices"])
    assert off > 0
    assert acc["balance"] == -off  # the concession is credit on the account
