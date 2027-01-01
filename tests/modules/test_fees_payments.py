from httpx import AsyncClient

from app.core.clock import school_today
from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import random_phone
from tests.people_helpers import P


async def _invoiced(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    b = await kid(client, owner, setup, secs["Class 2 A"]["id"], "Bela")
    mother = await client.post(
        f"{P}/students/{a['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    gid = mother.json()["items"][0]["id"]
    await client.post(
        f"{P}/students/{b['id']}/guardians",
        headers=owner,
        json={"relation": "mother", "guardian_id": gid},
    )
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    return setup, owner, year, a, b


async def _account(client: AsyncClient, h: dict[str, str], sid: str) -> dict:  # type: ignore[type-arg]
    return (await client.get(f"{F}/students/{sid}/account", headers=h)).json()


async def test_counter_payment_for_the_whole_family(client: AsyncClient) -> None:
    setup, owner, _, a, b = await _invoiced(client)
    desk = await staff(setup, "front_desk")
    due_a = (await _account(client, owner, a["id"]))["balance"]
    due_b = (await _account(client, owner, b["id"]))["balance"]
    no_ref = await client.post(
        f"{F}/payments", headers=desk, json={"student_id": a["id"], "amount": 100, "method": "upi"}
    )
    assert no_ref.json()["error"]["code"] == "fees.reference"
    r = await client.post(
        f"{F}/payments",
        headers=desk,
        json={
            "student_id": a["id"],
            "amount": due_a + due_b + 50_000,
            "method": "cash",
            "payer_name": "Neha Rao",
            "whole_family": True,
        },
    )
    assert r.status_code == 201, r.text
    pay = r.json()
    from datetime import date

    from app.modules.fees.payments import financial_year

    fy = financial_year(date.fromisoformat(pay["received_on"]))[1]
    assert pay["receipt_number"].endswith("/R/" + fy + "/00001")
    assert pay["unallocated"] == 50_000
    acc_a, acc_b = await _account(client, owner, a["id"]), await _account(client, owner, b["id"])
    assert acc_a["invoices"][0]["status"] == "paid"
    assert acc_b["invoices"][0]["status"] == "paid"
    assert acc_a["balance"] == -50_000  # paid ahead
    assert acc_b["balance"] == 0
    pdf = await client.get(f"{F}/payments/{pay['id']}/receipt.pdf", headers=desk)
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")
    assert b"Neha Rao" in pdf.content
    second = await client.post(
        f"{F}/payments", headers=desk, json={"student_id": b["id"], "amount": 100, "method": "cash"}
    )
    assert second.json()["receipt_number"].endswith("/00002")


async def test_cheque_waits_then_bounces(client: AsyncClient) -> None:
    setup, owner, _, a, _ = await _invoiced(client)
    desk = await staff(setup, "front_desk")
    accountant = await staff(setup, "accountant")
    due = (await _account(client, owner, a["id"]))["balance"]
    chq = (
        await client.post(
            f"{F}/payments",
            headers=desk,
            json={"student_id": a["id"], "amount": due, "method": "cheque", "reference": "000123"},
        )
    ).json()
    assert chq["status"] == "pending"
    assert (await _account(client, owner, a["id"]))["balance"] == due
    assert (await client.post(f"{F}/payments/{chq['id']}/bounce", headers=desk)).status_code == 403
    cleared = await client.post(f"{F}/payments/{chq['id']}/clear", headers=desk, json={})
    assert cleared.json()["status"] == "cleared"
    assert (await _account(client, owner, a["id"]))["balance"] == 0
    again = await client.post(f"{F}/payments/{chq['id']}/clear", headers=desk, json={})
    assert again.json()["error"]["code"] == "fees.not_pending_cheque"
    bounced = await client.post(f"{F}/payments/{chq['id']}/bounce", headers=accountant)
    assert bounced.json()["status"] == "bounced"
    acc = await _account(client, owner, a["id"])
    assert acc["balance"] == due
    assert acc["invoices"][0]["status"] == "open"
    pdf = await client.get(f"{F}/payments/{chq['id']}/receipt.pdf", headers=owner)
    assert b"BOUNCED" in pdf.content


async def test_advance_is_used_on_the_next_invoice(client: AsyncClient) -> None:
    from datetime import timedelta

    _setup, owner, year, a, _ = await _invoiced(client)
    due = (await _account(client, owner, a["id"]))["balance"]
    await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": a["id"], "amount": due + 1_000_000, "method": "cash"},
    )
    later = str(school_today() + timedelta(days=90))
    r = await client.post(
        f"{F}/invoices/generate",
        headers=owner,
        params={"year_id": year["id"], "dry_run": "false", "up_to": later},
    )
    assert r.json()["invoices"] == 2
    acc = await _account(client, owner, a["id"])
    q2 = acc["invoices"][1]
    assert q2["status"] == "part_paid"
    assert q2["paid"] == 1_000_000
    assert acc["balance"] == q2["due"]
    assert acc["payments"][0]["unallocated"] == 0


async def test_outsiders_cannot_pay_or_read(client: AsyncClient) -> None:
    setup, _owner, _, a, _ = await _invoiced(client)
    teacher = await staff(setup, "subject_teacher")
    r = await client.post(
        f"{F}/payments",
        headers=teacher,
        json={"student_id": a["id"], "amount": 100, "method": "cash"},
    )
    assert r.status_code == 403
