"""Mid-year pupils, one-time heads, invoices raised by hand, voided invoices, cancelled
receipts, concessions reaching issued invoices and financial-year receipt numbers."""

from datetime import date, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text

from app.core.clock import school_today
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.fees.concessions import apply_lines
from app.modules.fees.ledger import trial_balance
from app.modules.fees.models import Concession
from app.modules.fees.payments import financial_year
from tests.fees_helpers import F, fee_school, kid, staff
from tests.people_helpers import P

TUI, ADM, TRN = 1_200_000, 500_000, 300_001  # one quarter of each head in fee_school


def far() -> str:
    return str(school_today() + timedelta(days=400))


async def _account(client: AsyncClient, h: dict[str, str], sid: str) -> dict[str, Any]:
    r = await client.get(f"{F}/students/{sid}/account", headers=h)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


async def _generate(
    client: AsyncClient, h: dict[str, str], year: dict[str, Any], up_to: str = ""
) -> dict[str, Any]:
    params = {"year_id": year["id"], "dry_run": "false"}
    if up_to:
        params["up_to"] = up_to
    r = await client.post(f"{F}/invoices/generate", headers=h, params=params)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


async def _balanced(setup: Any) -> dict[str, int]:
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        tb = await trial_balance(db, setup.jaipur)
    assert sum(tb.values()) == 0
    return tb


async def _actions(setup: Any, prefix: str) -> list[str]:
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        rows = await db.execute(
            text("SELECT action FROM audit_event WHERE action LIKE :p ORDER BY seq"),
            {"p": prefix + "%"},
        )
        return list(rows.scalars())


# Mid-year pupils and one-time heads ------------------------------------------------------


async def test_a_pupil_admitted_mid_year_skips_instalments_due_before(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    late = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Lata", admitted=school_today())
    await _generate(client, owner, year, far())
    invs = (await _account(client, owner, late["id"]))["invoices"]
    # the first quarter fell due 20 days before Lata was admitted
    assert [i["label"] for i in invs] == ["Quarter 2", "Quarter 3", "Quarter 4"]
    # the admission fee goes on the first quarter she is billed for
    assert invs[0]["gross"] == TUI + ADM + TRN - 1  # the odd paisa of transport sits on Q1
    assert [i["gross"] for i in invs[1:]] == [TUI + TRN - 1, TUI + TRN - 1]
    await _balanced(setup)


async def test_one_time_heads_are_billed_only_to_pupils_new_this_year(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    sec = secs["Class 1 A"]["id"]
    new = await kid(client, owner, setup, sec, "Naya")
    moved_up = await kid(client, owner, setup, sec, "Mohan", previous_status="same_school")
    long_ago = await kid(
        client, owner, setup, sec, "Lalit", admitted=school_today() - timedelta(days=900)
    )
    await _generate(client, owner, year)
    q1 = {
        s: (await _account(client, owner, x["id"]))["invoices"][0]["gross"]
        for s, x in (("new", new), ("moved_up", moved_up), ("long_ago", long_ago))
    }
    assert q1 == {"new": TUI + ADM + TRN, "moved_up": TUI + TRN, "long_ago": TUI + TRN}


async def test_an_invoice_raised_by_hand_for_one_pupil(client: AsyncClient) -> None:
    setup, owner, year, secs, heads, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    body = {
        "student_id": a["id"],
        "year_id": year["id"],
        "head_id": heads["ADM"],
        "amount": 250_000,
        "due_on": str(school_today() + timedelta(days=7)),
        "reason": "Admission fee agreed late by the principal",
    }
    desk = await staff(setup, "front_desk")
    assert (await client.post(f"{F}/invoices/ad-hoc", headers=desk, json=body)).status_code == 403
    accountant = await staff(setup, "accountant")
    r = await client.post(f"{F}/invoices/ad-hoc", headers=accountant, json=body)
    assert r.status_code == 201, r.text
    inv = r.json()
    assert (inv["ad_hoc"], inv["gross"], inv["due"], inv["note"]) == (
        True,
        250_000,
        250_000,
        body["reason"],
    )
    acc = await _account(client, owner, a["id"])
    assert acc["balance"] == 250_000
    assert acc["invoices"][0]["lines"][0]["head"] == "ADM"
    tb = await _balanced(setup)
    assert tb["income:ADM"] == -250_000
    assert await _actions(setup, "fees.invoice.ad_hoc") == ["fees.invoice.ad_hoc"]


# Voiding invoices -------------------------------------------------------------------------


async def test_void_an_invoice_and_move_what_was_paid(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year, far())
    invs = (await _account(client, owner, a["id"]))["invoices"]
    q1, q2 = invs[0], invs[1]
    accountant = await staff(setup, "accountant")
    # nothing paid: voided at once, and it leaves the dues
    r = await client.post(
        f"{F}/invoices/{q2['id']}/void", headers=accountant, json={"reason": "Billed twice"}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["void_reason"]) == ("cancelled", "Billed twice")
    again = await client.post(
        f"{F}/invoices/{q2['id']}/void", headers=accountant, json={"reason": "Billed twice"}
    )
    assert again.json()["error"]["code"] == "fees.invoice_void"
    total = sum(i["due"] for i in invs) - q2["due"]
    assert (await _account(client, owner, a["id"]))["balance"] == total
    # paid: refused unless the payment is moved; then it pays the next dues instead
    await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": a["id"], "amount": q1["due"], "method": "cash"},
    )
    refused = await client.post(
        f"{F}/invoices/{q1['id']}/void", headers=accountant, json={"reason": "Wrong class"}
    )
    assert refused.json()["error"]["code"] == "fees.invoice_paid"
    moved = await client.post(
        f"{F}/invoices/{q1['id']}/void",
        headers=accountant,
        json={"reason": "Wrong class", "move_payments": True},
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["paid"], moved.json()["status"]) == (0, "cancelled")
    acc = await _account(client, owner, a["id"])
    by_id = {i["id"]: i for i in acc["invoices"]}
    assert by_id[invs[2]["id"]]["paid"] == min(q1["due"], invs[2]["due"])  # Q3 paid from it
    assert acc["balance"] == total - q1["due"] - q1["due"]  # Q1 gone, and its money reused
    totals = (
        await client.get(
            f"{F}/student-totals", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    assert totals[0]["due"] == acc["balance"]
    await _balanced(setup)
    assert len(await _actions(setup, "fees.invoice.voided")) == 2


async def test_leaving_voids_future_unpaid_invoices(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year, far())
    q1 = (await _account(client, owner, a["id"]))["invoices"][0]
    r = await client.post(
        f"{P}/students/{a['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Pune"},
    )
    assert r.status_code == 200, r.text
    acc = await _account(client, owner, a["id"])
    states = [(i["label"], i["status"], i["void_reason"]) for i in acc["invoices"]]
    assert states == [
        ("Quarter 1", "open", None),  # already due: still owed
        ("Quarter 2", "cancelled", "left school"),
        ("Quarter 3", "cancelled", "left school"),
        ("Quarter 4", "cancelled", "left school"),
    ]
    assert acc["balance"] == q1["due"]
    blocked = await client.post(
        f"{P}/students/{a['id']}/transfer-certificate", headers=owner, json={}
    )
    assert blocked.json()["error"]["details"]["open_dues"] == q1["due"]  # not the whole year
    await _balanced(setup)


# Cancelling receipts ----------------------------------------------------------------------


async def test_cancel_a_receipt_needs_a_second_person(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year)
    due = (await _account(client, owner, a["id"]))["balance"]
    desk = await staff(setup, "front_desk")
    accountant = await staff(setup, "accountant")
    pay = (
        await client.post(
            f"{F}/payments",
            headers=desk,
            json={"student_id": a["id"], "amount": due + 10_000, "method": "cash"},
        )
    ).json()
    url = f"{F}/payments/{pay['id']}/cancel"
    assert (await client.post(url, headers=desk, json={"reason": "Typed twice"})).status_code == 403
    asked = await client.post(url, headers=accountant, json={"reason": "Typed twice"})
    assert asked.status_code == 200, asked.text
    assert (asked.json()["status"], asked.json()["cancel_pending"]) == ("cleared", True)
    waiting = await client.get(
        f"{F}/payments",
        headers=owner,
        params={"school_id": str(setup.jaipur), "cancel_pending": "true"},
    )
    assert [p["id"] for p in waiting.json()["items"]] == [pay["id"]]
    twice = await client.post(url, headers=accountant, json={"reason": "Typed twice"})
    assert twice.json()["error"]["code"] == "fees.receipt_cancel_pending"
    self_ok = await client.post(f"{url}/decide", headers=accountant, json={"approve": True})
    assert self_ok.json()["error"]["code"] == "access.maker_is_checker"
    done = await client.post(f"{url}/decide", headers=owner, json={"approve": True})
    assert done.status_code == 200, done.text
    out = done.json()
    assert (out["status"], out["receipt_number"], out["unallocated"]) == (
        "cancelled",
        pay["receipt_number"],
        0,
    )
    acc = await _account(client, owner, a["id"])
    assert acc["balance"] == due
    assert acc["invoices"][0]["status"] == "open"
    tb = await _balanced(setup)
    assert tb.get("cash", 0) == 0
    assert "refunds_paid" not in tb  # nothing booked as money going out
    pdf = await client.get(f"{F}/payments/{pay['id']}/receipt.pdf", headers=owner)
    assert b"CANCELLED" in pdf.content
    book = await client.get(
        f"{F}/reports/day-book", headers=owner, params={"school_id": str(setup.jaipur)}
    )
    row = next(
        ln for ln in book.content.decode("utf-8-sig").splitlines() if pay["receipt_number"] in ln
    )
    assert ",cancelled," in row  # the number stays in the book, marked, and isn't counted
    again = await client.post(url, headers=owner, json={"reason": "Typed twice"})
    assert again.json()["error"]["code"] == "fees.receipt_not_cancellable"
    assert await _actions(setup, "fees.receipt.cancel") == [
        "fees.receipt.cancel_requested",
        "fees.receipt.cancelled",
    ]


async def test_cancel_at_once_when_one_person_is_enough(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    b = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Bela")
    await _generate(client, owner, year)
    s = await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={
            "module": "fees",
            "key": "receipt_cancel_needs_two_people",
            "value": False,
            "school_id": str(setup.jaipur),
        },
    )
    assert s.status_code == 200, s.text
    pay = (
        await client.post(
            f"{F}/payments",
            headers=owner,
            json={"student_id": b["id"], "amount": 5_000, "method": "cash"},
        )
    ).json()
    r = await client.post(
        f"{F}/payments/{pay['id']}/cancel", headers=owner, json={"reason": "Wrong pupil"}
    )
    assert r.json()["status"] == "cancelled"
    assert (await _account(client, owner, b["id"]))["invoices"][0]["paid"] == 0
    # a cheque still waiting to clear can be cancelled too, with nothing to reverse
    chq = (
        await client.post(
            f"{F}/payments",
            headers=owner,
            json={"student_id": a["id"], "amount": 5_000, "method": "cheque", "reference": "77"},
        )
    ).json()
    r = await client.post(
        f"{F}/payments/{chq['id']}/cancel", headers=owner, json={"reason": "Cheque returned"}
    )
    assert r.json()["status"] == "cancelled"
    await _balanced(setup)


# Concessions ------------------------------------------------------------------------------


def _c(code: str, kind: str, value: int, heads: list[str]) -> Concession:
    return Concession(code=code, kind=kind, value=value, head_kinds=heads)


def test_a_fixed_concession_is_split_across_the_lines_it_covers() -> None:
    fixed = _c("STAFF", "amount", 500_000, ["tuition", "development"])
    out = apply_lines(
        [(1_200_000, "tuition"), (300_000, "development"), (9_999, "transport")], [fixed]
    )
    offs = [sum(a for _, a in taken) for _, taken in out]
    assert sum(offs) == 500_000  # once per invoice, not once per line
    assert offs == [400_000, 100_000, 0]
    # scaled by the instalment's share, and never more than the lines hold
    out = apply_lines([(1_000, "tuition"), (333, "development")], [fixed], 25)
    assert [n for n, _ in out] == [0, 0]
    odd = apply_lines(
        [(1, "tuition"), (1, "development"), (1, "tuition")],
        [_c("X", "amount", 2, ["tuition", "development"])],
    )
    assert sum(sum(a for _, a in t) for _, t in odd) == 2


async def test_a_concession_approved_later_reaches_issued_invoices(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year, far())
    invs = (await _account(client, owner, a["id"]))["invoices"]
    # Q1 fully paid, Q2 part paid
    await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": a["id"], "amount": invs[0]["due"] + 100_000, "method": "cash"},
    )
    c = await client.post(
        f"{F}/concessions",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "SIB",
            "name": "Sibling",
            "kind": "percent",
            "value": 50,
            "head_kinds": ["tuition"],
        },
    )
    asked = await client.post(
        f"{F}/student-concessions",
        headers=owner,
        json={
            "student_id": a["id"],
            "concession_id": c.json()["id"],
            "year_id": year["id"],
            "reason": "Elder brother in class 7",
        },
    )
    accountant = await staff(setup, "accountant")
    r = await client.post(
        f"{F}/student-concessions/{asked.json()['id']}/decide",
        headers=accountant,
        json={"approve": True},
    )
    assert r.status_code == 200, r.text
    after = (await _account(client, owner, a["id"]))["invoices"]
    # Every quarter takes half the tuition, Q1 too though it was paid in full: what was paid
    # for it beyond its new total is credit, which pays the next dues
    assert [i["concession"] for i in after] == [TUI // 2] * 4
    assert after[1]["lines"][0]["concessions"] == ["SIB"]
    tb = await _balanced(setup)
    assert tb["concession:SIB"] == 4 * TUI // 2
    acc = await _account(client, owner, a["id"])
    assert acc["balance"] == sum(i["due"] for i in after)


async def test_a_concession_beyond_what_is_left_becomes_credit(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year, far())
    invs = (await _account(client, owner, a["id"]))["invoices"]
    # Q2 part paid by all but Rs 100
    await client.post(
        f"{F}/payments",
        headers=owner,
        json={
            "student_id": a["id"],
            "amount": invs[0]["due"] + invs[1]["due"] - 10_000,
            "method": "cash",
        },
    )
    c = await client.post(
        f"{F}/concessions",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "MERIT",
            "name": "Merit",
            "kind": "percent",
            "value": 100,
            "head_kinds": ["tuition"],
            "needs_approval": False,
        },
    )
    r = await client.post(
        f"{F}/student-concessions",
        headers=owner,
        json={
            "student_id": a["id"],
            "concession_id": c.json()["id"],
            "year_id": year["id"],
            "reason": "First in the district",
        },
    )
    assert r.json()["status"] == "approved"
    after = (await _account(client, owner, a["id"]))["invoices"]
    q2 = after[1]
    assert q2["status"] == "paid"
    # Q1, paid in full, has its tuition taken off too, and what was paid for it comes back
    # as credit (the school's choice: a concession after paying is credit, not nothing)
    assert after[0]["status"] == "paid"
    assert after[0]["concession"] == TUI
    # what Q1 and Q2 were paid beyond their new totals pays Q3 and Q4 (now transport only);
    # the rest stays as credit
    assert [(i["paid"], i["status"]) for i in after[2:]] == [(TRN - 1, "paid")] * 2
    over = TUI + (TUI - 10_000) - 2 * (TRN - 1)
    assert (await _account(client, owner, a["id"]))["balance"] == -over
    await _balanced(setup)


# Financial-year receipt numbers -----------------------------------------------------------


def test_the_financial_year_runs_april_to_march() -> None:
    assert financial_year(date(2027, 3, 31)) == (2026, "2026-27")
    assert financial_year(date(2027, 4, 1)) == (2027, "2027-28")
    assert financial_year(date(2027, 1, 1)) == (2026, "2026-27")
    assert financial_year(date(2099, 12, 31)) == (2099, "2099-00")


async def test_receipt_numbers_restart_each_april(client: AsyncClient) -> None:
    setup, owner, _year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    today = school_today()
    fy_start = date(financial_year(today)[0], 4, 1)
    numbers = []
    for on in (fy_start - timedelta(days=1), fy_start, date(fy_start.year + 1, 1, 1)):
        if on > today:
            continue
        r = await client.post(
            f"{F}/payments",
            headers=owner,
            json={"student_id": a["id"], "amount": 100, "method": "cash", "received_on": str(on)},
        )
        assert r.status_code == 201, r.text
        numbers.append(r.json()["receipt_number"])
    prev, this = financial_year(fy_start - timedelta(days=1))[1], financial_year(fy_start)[1]
    want = [f"/R/{prev}/00001", f"/R/{this}/00001", f"/R/{this}/00002"][: len(numbers)]
    assert [n[n.index("/R/") :] for n in numbers] == want
