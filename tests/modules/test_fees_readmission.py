"""A pupil who left and comes back keeps their fee setup: their concessions come back, their
new place is billed from the day they came back (not for the time away), what they paid
before leaving stays paid, and money on account pays the new invoices. The readmission says
what was carried over, and it is audited."""

from datetime import date, timedelta
from typing import Any

from httpx import AsyncClient

from app.core.clock import school_today
from tests.academic_helpers import make_year
from tests.fees_helpers import F, fee_school, kid, staff
from tests.modules.test_fees_corrections import (
    ADM,
    TRN,
    TUI,
    _account,
    _actions,
    _balanced,
    _generate,
    far,
)
from tests.people_helpers import A, P

TODAY = school_today()


async def _concession(
    client: AsyncClient,
    owner: dict[str, str],
    setup: Any,
    year: Any,
    sid: str,
    code: str,
    needs_approval: bool = True,
) -> str:
    c = await client.post(
        f"{F}/concessions",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": code,
            "name": code.title(),
            "kind": "percent",
            "value": 50,
            "head_kinds": ["tuition"],
            "needs_approval": needs_approval,
        },
    )
    assert c.status_code == 201, c.text
    asked = await client.post(
        f"{F}/student-concessions",
        headers=owner,
        json={
            "student_id": sid,
            "concession_id": c.json()["id"],
            "year_id": year["id"],
            "reason": "Elder brother in class 7",
        },
    )
    assert asked.status_code == 201, asked.text
    if needs_approval:
        r = await client.post(
            f"{F}/student-concessions/{asked.json()['id']}/decide",
            headers=await staff(setup, "accountant"),
            json={"approve": True},
        )
        assert r.status_code == 200, r.text
    return str(c.json()["id"])


async def _leave(client: AsyncClient, owner: dict[str, str], sid: str, on: date) -> None:
    r = await client.post(
        f"{P}/students/{sid}/leave",
        headers=owner,
        json={"on": str(on), "reason": "Family moved to Pune"},
    )
    assert r.status_code == 200, r.text


async def _readmit(
    client: AsyncClient, owner: dict[str, str], sid: str, section: str, on: date
) -> dict[str, Any]:
    r = await client.post(
        f"{P}/students/{sid}/readmit",
        headers=owner,
        json={"enrolment": {"section_id": section, "joined_on": str(on)}, "reason": "Back"},
    )
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()
    assert data["status"] == "enrolled"
    return data


def _by_state(invoices: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return sorted((i["label"], i["status"]) for i in invoices)


async def test_back_in_the_same_year(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    asha = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await kid(client, owner, setup, secs["Class 1 A"]["id"], "Bela")
    await _concession(client, owner, setup, year, asha["id"], "SIB")
    await _generate(client, owner, year, far())
    q1 = (await _account(client, owner, asha["id"]))["invoices"][0]
    paid = await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": asha["id"], "amount": q1["due"], "method": "cash"},
    )
    assert paid.status_code == 201, paid.text
    # Quarter 1 is paid; she leaves before Quarter 2 is due and the rest is voided.
    await _leave(client, owner, asha["id"], TODAY - timedelta(days=10))
    # Money paid in while she was away waits on her account.
    extra = await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": asha["id"], "amount": 50_000, "method": "cash"},
    )
    assert extra.status_code == 201, extra.text

    # She comes back after Quarter 2 fell due, into the other section.
    back_on = TODAY + timedelta(days=70)
    data = await _readmit(client, owner, asha["id"], secs["Class 1 B"]["id"], back_on)
    fees = data["carried_over"]["fees"]
    assert fees["concessions"] == [
        {"code": "SIB", "name": "Sib", "status": "approved", "how": "kept"}
    ]
    assert [i["label"] for i in fees["invoices"]] == ["Quarter 3", "Quarter 4"]
    # Tuition at half with the concession, transport in full, no second admission fee.
    assert [i["amount"] for i in fees["invoices"]] == [TUI // 2 + TRN - 1] * 2
    assert fees["paid_before_leaving"] == [q1["number"]]
    assert fees["not_billed_while_away"] == 1  # Quarter 2
    assert fees["credit_used"] == 50_000
    assert fees["invoices"][0]["due"] == TUI // 2 + TRN - 1 - 50_000

    acc = await _account(client, owner, asha["id"])
    assert _by_state(acc["invoices"]) == [
        ("Quarter 1", "paid"),
        ("Quarter 2", "cancelled"),
        ("Quarter 3", "cancelled"),
        ("Quarter 3", "part_paid"),
        ("Quarter 4", "cancelled"),
        ("Quarter 4", "open"),
    ]
    assert acc["balance"] == 2 * (TUI // 2 + TRN - 1) - 50_000
    # A later invoice run for the whole year bills nobody twice, nor the time away.
    again = await _generate(client, owner, year, far())
    assert again["invoices"] == 0
    assert len((await _account(client, owner, asha["id"]))["invoices"]) == 6
    assert await _actions(setup, "fees.readmission.carried_over") == [
        "fees.readmission.carried_over"
    ]
    await _balanced(setup)


async def test_away_before_anything_fell_due(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    asha = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year, far())
    before = (await _account(client, owner, asha["id"]))["invoices"]
    await _leave(client, owner, asha["id"], TODAY - timedelta(days=30))
    # Everything was unpaid and due after she left, admission fee included.
    assert {i["status"] for i in (await _account(client, owner, asha["id"]))["invoices"]} == {
        "cancelled"
    }
    data = await _readmit(client, owner, asha["id"], secs["Class 1 A"]["id"], TODAY)
    fees = data["carried_over"]["fees"]
    # Quarter 1 fell due while she was away; the rest is billed again, and the admission
    # fee she was never billed for goes on the first of them.
    assert fees["not_billed_while_away"] == 1
    assert [i["label"] for i in fees["invoices"]] == ["Quarter 2", "Quarter 3", "Quarter 4"]
    assert fees["invoices"][0]["amount"] == before[1]["gross"] + ADM
    assert fees["credit_used"] == 0
    await _balanced(setup)


async def test_back_in_a_later_year(client: AsyncClient) -> None:
    setup, owner, year, secs, heads, _ = await fee_school(client)
    asha = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _concession(client, owner, setup, year, asha["id"], "SIB")
    await _concession(client, owner, setup, year, asha["id"], "STAFF", needs_approval=False)
    await _generate(client, owner, year, far())
    await _leave(client, owner, asha["id"], TODAY)

    start = date.fromisoformat(str(year["end_date"])) + timedelta(days=1)
    nxt = await make_year(client, owner, setup.jaipur, start=start, board="cbse")
    await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": nxt["id"], "from_grade": "2", "to_grade": "2", "sections": 1},
    )
    tree = (await client.get(f"{A}/structure", headers=owner, params={"year_id": nxt["id"]})).json()
    second = tree["classes"][0]["sections"][0]["id"]
    span = (date.fromisoformat(str(nxt["end_date"])) - start).days
    dues = [start + timedelta(days=span * n // 5) for n in range(4)]
    st = await client.post(
        f"{F}/structures",
        headers=owner,
        json={
            "year_id": nxt["id"],
            "name": "Primary next",
            "grade_levels": ["2"],
            "lines": [
                {"head_id": heads["TUI"], "amount": 4_800_000},
                {"head_id": heads["ADM"], "amount": 500_000},
            ],
            "instalments": [
                {"label": f"Term {n}", "due_on": str(d), "percent": 25}
                for n, d in enumerate(dues, start=1)
            ],
        },
    )
    assert st.status_code == 201, st.text
    ok = await client.post(
        f"{F}/structures/{st.json()['id']}/approve",
        headers=owner,
        json={"approval_reference": "SLFC/2027/04"},
    )
    assert ok.status_code == 200, ok.text
    await kid(client, owner, setup, second, "Bela")
    await _generate(client, owner, nxt, str(dues[-1]))

    back_on = dues[0] + timedelta(days=1)
    data = await _readmit(client, owner, asha["id"], second, back_on)
    fees = data["carried_over"]["fees"]
    # Each concession is asked for again for the new year: the one that needs an approval
    # waits for it, the one that doesn't is given at once.
    assert sorted((c["code"], c["status"], c["how"]) for c in fees["concessions"]) == [
        ("SIB", "pending", "requested"),
        ("STAFF", "approved", "requested"),
    ]
    # Billed from the day she came back; no admission fee, as she was a pupil before.
    assert [i["label"] for i in fees["invoices"]] == ["Term 2", "Term 3", "Term 4"]
    assert [i["amount"] for i in fees["invoices"]] == [TUI // 2] * 3
    assert fees["not_billed_while_away"] == 0
    listed = await client.get(
        f"{F}/student-concessions",
        headers=owner,
        params={"school_id": str(setup.jaipur)},
    )
    assert listed.status_code == 200, listed.text
    reasons = [c["reason"] for c in listed.json()["items"] if c["year_id"] == nxt["id"]]
    assert len(reasons) == 2
    assert all(r.startswith(f"Back from {year['name']}: ") for r in reasons), reasons
    # A later run for the new year doesn't bill the term she was away.
    assert (await _generate(client, owner, nxt, str(dues[-1])))["invoices"] == 0
    await _balanced(setup)


async def test_no_fees_module_no_fees_carried(client: AsyncClient) -> None:
    from tests.people_helpers import add_student, school_year

    setup, owner, _year, secs = await school_year(client)
    pupil = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    await _leave(client, owner, pupil["id"], TODAY)
    data = await _readmit(client, owner, pupil["id"], secs["Class 6 B"]["id"], TODAY)
    assert data["carried_over"] == {}
