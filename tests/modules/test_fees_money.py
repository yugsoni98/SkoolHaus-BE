"""Money that moves after the fact: cheques that bounce after a refund, refunds of a deposit,
refunds that fail or race, late fees around cheques and backdated receipts, waivers, the
school's own day for online receipts, and day books that don't change afterwards."""

import csv
import io
import time
from datetime import datetime, timedelta
from typing import Any

from httpx import AsyncClient

from app.core.clock import SCHOOL_TZ, school_today
from app.modules.fees import gateway
from app.modules.fees.gateway import Credentials, Fake
from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import random_phone
from tests.people_helpers import P

SECRET = "whsec_test_123456"
CREDS = Credentials("rzp_test_key", "secret_test_key", SECRET)
LATE = {"grace_days": 0, "kind": "per_day", "amount": 1_000, "cap": 100_000}


async def _account(client: AsyncClient, h: dict[str, str], sid: str) -> dict[str, Any]:
    r = await client.get(f"{F}/students/{sid}/account", headers=h)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


async def _balanced(setup) -> dict[str, int]:  # type: ignore[no-untyped-def]
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.fees.ledger import trial_balance

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        tb = await trial_balance(db, setup.jaipur)
    assert sum(tb.values()) == 0
    return tb


async def _pay(client: AsyncClient, h: dict[str, str], **body: Any) -> dict[str, Any]:
    r = await client.post(f"{F}/payments", headers=h, json=body)
    assert r.status_code == 201, r.text
    out: dict[str, Any] = r.json()
    return out


async def _one(client: AsyncClient, late: dict[str, Any] | None = None):  # type: ignore[no-untyped-def]
    setup, owner, year, secs, heads, _ = await fee_school(client, late=late)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    r = await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    assert r.status_code == 200, r.text
    return setup, owner, year, secs, heads, a


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


# Cheques --------------------------------------------------------------------------------


async def test_a_cheque_can_bounce_after_a_partial_refund(client: AsyncClient) -> None:
    setup, owner, _, _, _, a = await _one(client)
    accountant = await staff(setup, "accountant")
    due = (await _account(client, owner, a["id"]))["balance"]
    chq = await _pay(
        client, owner, student_id=a["id"], amount=due, method="cheque", reference="778899"
    )
    await client.post(f"{F}/payments/{chq['id']}/clear", headers=owner, json={})
    r = await client.post(
        f"{F}/payments/{chq['id']}/refund",
        headers=accountant,
        json={"amount": 10_000, "reason": "Transport not used"},
    )
    assert r.status_code == 201, r.text
    assert (await _account(client, owner, a["id"]))["balance"] == 10_000
    bounced = await client.post(f"{F}/payments/{chq['id']}/bounce", headers=accountant)
    assert bounced.status_code == 200, bounced.text
    assert bounced.json()["status"] == "bounced"
    acc = await _account(client, owner, a["id"])
    # everything the cheque paid is due again, and the refund given on it is billed back
    assert acc["balance"] == due + 10_000
    back = [i for i in acc["invoices"] if i["label"] == "Refund on a bounced cheque"]
    assert [i["due"] for i in back] == [10_000]
    tb = await _balanced(setup)
    assert tb.get("bounced_refunds", 0) == 0


async def test_a_whole_family_cheque_settles_every_child_when_it_clears(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs, _, a = await _one(client)
    b = await kid(client, owner, setup, secs["Class 2 A"]["id"], "Bela")
    mother = await client.post(
        f"{P}/students/{a['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    await client.post(
        f"{P}/students/{b['id']}/guardians",
        headers=owner,
        json={"relation": "mother", "guardian_id": mother.json()["items"][0]["id"]},
    )
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    due_a = (await _account(client, owner, a["id"]))["balance"]
    due_b = (await _account(client, owner, b["id"]))["balance"]
    chq = await _pay(
        client,
        owner,
        student_id=a["id"],
        amount=due_a + due_b,
        method="cheque",
        reference="112233",
        whole_family=True,
    )
    assert chq["whole_family"] is True
    # the clerk who clears it needn't tick "whole family" again
    cleared = await client.post(f"{F}/payments/{chq['id']}/clear", headers=owner, json={})
    assert cleared.json()["cleared_on"] == str(school_today())
    assert (await _account(client, owner, a["id"]))["balance"] == 0
    assert (await _account(client, owner, b["id"]))["balance"] == 0
    await _balanced(setup)


# Refunds --------------------------------------------------------------------------------


async def test_a_caution_deposit_is_given_back_without_reopening_dues(
    client: AsyncClient,
) -> None:
    setup, owner, year, _, heads, a = await _one(client)
    accountant = await staff(setup, "accountant")
    dep = await client.post(
        f"{F}/heads",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "DEP",
            "name": {"en": "Caution deposit"},
            "kind": "other",
            "refundable": True,
        },
    )
    inv = await client.post(
        f"{F}/invoices/ad-hoc",
        headers=owner,
        json={
            "student_id": a["id"],
            "year_id": year["id"],
            "head_id": dep.json()["id"],
            "amount": 500_000,
            "due_on": str(school_today()),
            "reason": "Caution deposit on admission",
        },
    )
    assert inv.status_code == 201, inv.text
    due = (await _account(client, owner, a["id"]))["balance"]
    pay = await _pay(client, owner, student_id=a["id"], amount=due, method="cash")
    url = f"{F}/payments/{pay['id']}/refund"
    wrong = await client.post(
        url,
        headers=accountant,
        json={"amount": 10_000, "reason": "Leaving", "head_id": heads["TUI"]},
    )
    assert wrong.json()["error"]["code"] == "fees.head_not_refundable"
    too_much = await client.post(
        url,
        headers=accountant,
        json={"amount": 500_001, "reason": "Leaving", "head_id": dep.json()["id"]},
    )
    assert too_much.json()["error"]["code"] == "fees.refund_amount"
    r = await client.post(
        url,
        headers=accountant,
        json={"amount": 500_000, "reason": "Leaving school", "head_id": dep.json()["id"]},
    )
    assert r.status_code == 201, r.text
    assert r.json()["head_id"] == dep.json()["id"]
    acc = await _account(client, owner, a["id"])
    assert acc["balance"] == 0  # nothing reopened
    assert all(i["status"] == "paid" for i in acc["invoices"])
    again = await client.post(
        url,
        headers=accountant,
        json={"amount": 1, "reason": "Leaving school", "head_id": dep.json()["id"]},
    )
    assert again.json()["error"]["code"] == "fees.refund_amount"
    tb = await _balanced(setup)
    assert tb.get("income:DEP", 0) == 0
    assert tb["cash"] == due - 500_000


async def _online(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, _year, _secs, _heads, a = await _one(client)
    r = await client.put(
        f"{F}/gateway-account",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "provider": "fake",
            "key_id": CREDS.key_id,
            "key_secret": CREDS.key_secret,
            "webhook_secret": SECRET,
        },
    )
    assert r.status_code == 200, r.text
    return setup, owner, a, r.json()["webhook_path"]


async def _pay_online(
    client: AsyncClient, owner: dict[str, str], a: dict[str, Any], hook: str, at: int
) -> dict[str, Any]:
    order = (
        await client.post(f"{F}/online/orders", headers=owner, json={"student_id": a["id"]})
    ).json()
    body, headers = Fake(CREDS).capture(order["provider_order_id"], at)
    assert (await client.post(hook, content=body, headers=headers)).json()["status"] == "recorded"
    pays = (await _account(client, owner, a["id"]))["payments"]
    out: dict[str, Any] = pays[-1]
    return out


async def test_a_failed_refund_puts_everything_back(client: AsyncClient) -> None:
    setup, owner, a, hook = await _online(client)
    accountant = await staff(setup, "accountant")
    pay = await _pay_online(client, owner, a, hook, int(time.time()))
    assert (await _account(client, owner, a["id"]))["balance"] == 0
    r = await client.post(
        f"{F}/payments/{pay['id']}/refund",
        headers=accountant,
        json={"amount": 50_000, "reason": "Transport not used"},
    )
    assert r.json()["status"] == "pending"
    assert (await _account(client, owner, a["id"]))["balance"] == 50_000
    rid = next(k for k, v in gateway.FAKE.refunds.items() if v["payment_id"] == pay["reference"])
    body, headers = Fake(CREDS).event(
        "refund.failed", {"refund": {"entity": {"id": rid}}}, int(time.time())
    )
    assert (await client.post(hook, content=body, headers=headers)).json() == {
        "status": "refund_updated"
    }
    again = await client.post(hook, content=body, headers=headers)
    assert again.json()["status"] == "duplicate"
    acc = await _account(client, owner, a["id"])
    assert acc["balance"] == 0
    assert acc["payments"][-1]["refunded"] == 0
    assert acc["payments"][-1]["status"] == "cleared"
    listed = (
        await client.get(f"{F}/refunds", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()["items"]
    assert listed[0]["status"] == "failed"
    await _balanced(setup)
    book = _rows(
        (
            await client.get(
                f"{F}/reports/day-book", headers=owner, params={"school_id": str(setup.jaipur)}
            )
        ).text
    )
    assert not any(r[0].startswith("Refund on") for r in book)  # a failed refund isn't taken off
    assert float(book[-1][-1]) == pay["amount"] / 100


async def test_two_refunds_of_one_payment_at_once_cannot_both_go_through(
    client: AsyncClient,
) -> None:
    import uuid

    import pytest

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import TenantContext, tenant_scope
    from app.core.http.errors import Conflict
    from app.modules.fees import online
    from app.modules.fees.models import Payment

    setup, owner, _, _, _, a = await _one(client)
    pay = await _pay(client, owner, student_id=a["id"], amount=80_000, method="cash")
    pid = uuid.UUID(pay["id"])

    async def refund_in_its_own_session() -> None:
        async with unit_of_work() as db:
            row = await db.get(Payment, pid)
            assert row is not None
            await online.refund(db, row, 80_000, "Wrong child", None)

    with tenant_scope(TenantContext(org_id=setup.org_id)):
        # The second clerk opened the receipt before the first clerk's refund went through;
        # what they hold is out of date by the time they press refund.
        async with unit_of_work() as second:
            stale = await second.get(Payment, pid)
            assert stale is not None
            assert stale.refunded == 0
            await refund_in_its_own_session()
            with pytest.raises(Conflict):
                await online.refund(second, stale, 80_000, "Wrong child", None)
    accountant = await staff(setup, "accountant")
    late = await client.post(
        f"{F}/payments/{pay['id']}/refund",
        headers=accountant,
        json={"amount": 80_000, "reason": "Wrong child"},
    )
    assert late.json()["error"]["code"] == "fees.not_refundable"
    listed = (
        await client.get(f"{F}/refunds", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()["items"]
    assert len(listed) == 1
    await _balanced(setup)


# Late fees ------------------------------------------------------------------------------


async def _late_run(client: AsyncClient, h: dict[str, str], setup, **params: Any):  # type: ignore[no-untyped-def]
    return await client.post(
        f"{F}/late-fees/run", headers=h, params={"school_id": str(setup.jaipur), **params}
    )


async def test_no_late_fee_while_a_cheque_clears_and_none_for_a_backdated_receipt(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs, _, a = await _one(client, late=LATE)
    b = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Bela")
    c = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Chetan")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    first = (await _account(client, owner, a["id"]))["invoices"][0]
    overdue_days = (school_today() - datetime.fromisoformat(first["due_on"]).date()).days
    assert overdue_days > 5
    future = await _late_run(client, owner, setup, on=str(school_today() + timedelta(days=1)))
    assert future.json()["error"]["code"] == "fees.future_date"
    # Asha's parent hands in a cheque; it is still clearing when late fees run.
    chq = await _pay(
        client, owner, student_id=a["id"], amount=first["due"], method="cheque", reference="1"
    )
    assert (await _late_run(client, owner, setup)).status_code == 200
    assert (await _account(client, owner, a["id"]))["invoices"][0]["late_fee"] == 0
    bela = (await _account(client, owner, b["id"]))["invoices"][0]
    assert bela["late_fee"] == overdue_days * 1_000
    await client.post(f"{F}/payments/{chq['id']}/clear", headers=owner, json={})
    assert (await _account(client, owner, a["id"]))["invoices"][0]["status"] == "paid"
    # Chetan paid at the counter five days after the due date; the office enters it today.
    chetan = (await _account(client, owner, c["id"]))["invoices"][0]
    assert chetan["late_fee"] == overdue_days * 1_000
    paid_on = datetime.fromisoformat(chetan["due_on"]).date() + timedelta(days=5)
    await _pay(
        client,
        owner,
        student_id=c["id"],
        amount=chetan["gross"] - chetan["concession"] + 5_000,
        method="cash",
        received_on=str(paid_on),
    )
    chetan = (await _account(client, owner, c["id"]))["invoices"][0]
    assert chetan["late_fee"] == 5_000
    assert chetan["status"] == "paid"
    await _balanced(setup)


async def test_a_late_fee_waiver_is_recorded_and_can_stop_late_fee(client: AsyncClient) -> None:
    setup, owner, _, _, _, a = await _one(client, late=LATE)
    await _late_run(client, owner, setup)
    inv = (await _account(client, owner, a["id"]))["invoices"][0]
    charged = inv["late_fee"]
    assert charged > 5_000
    url = f"{F}/invoices/{inv['id']}/late-fee/waive"
    accountant = await staff(setup, "accountant")
    no = await client.post(url, headers=accountant, json={"reason": "Family in hospital"})
    assert no.status_code == 403
    principal = await staff(setup, "principal")
    too_much = await client.post(
        url, headers=principal, json={"reason": "Family in hospital", "amount": charged + 1}
    )
    assert too_much.json()["error"]["code"] == "fees.waiver_amount"
    part = await client.post(
        url, headers=principal, json={"reason": "Bank holiday on the due date", "amount": 5_000}
    )
    assert part.status_code == 200, part.text
    assert part.json()["late_fee"] == charged - 5_000
    await _late_run(client, owner, setup)  # running again doesn't charge the waived part back
    assert (await _account(client, owner, a["id"]))["invoices"][0]["late_fee"] == charged - 5_000
    full = await client.post(
        url, headers=principal, json={"reason": "Family in hospital", "stop_further": True}
    )
    assert full.json()["late_fee"] == 0
    assert full.json()["late_fee_stopped"] is True
    later = str(school_today())
    await _late_run(client, owner, setup, on=later)
    assert (await _account(client, owner, a["id"]))["invoices"][0]["late_fee"] == 0
    listed = (
        await client.get(
            f"{F}/late-fee-waivers", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    assert [(w["amount"], w["stop_further"]) for w in listed] == [
        (5_000, False),
        (charged - 5_000, True),
    ]
    assert listed[1]["reason"] == "Family in hospital"
    await _balanced(setup)

    from sqlalchemy import text

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        rows = (
            (
                await db.execute(
                    text("SELECT action FROM audit_event WHERE action = 'fees.late_fee.waived'")
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 2


# The school's day --------------------------------------------------------------------------


async def test_an_online_payment_just_after_midnight_belongs_to_that_day(
    client: AsyncClient,
) -> None:
    setup, owner, a, hook = await _online(client)
    today = school_today()
    half_past_midnight = datetime.combine(today, datetime.min.time(), SCHOOL_TZ) + timedelta(
        minutes=30
    )
    pay = await _pay_online(client, owner, a, hook, int(half_past_midnight.timestamp()))
    assert pay["received_on"] == str(today)  # 19:00 UTC the day before
    r = await client.post(
        f"{F}/reconcile", headers=owner, params={"school_id": str(setup.jaipur), "on": str(today)}
    )
    assert r.status_code == 200, r.text
    assert r.json()["checked"] == 1
    assert r.json()["issues"] == 0
    issues = (
        await client.get(
            f"{F}/recon-issues", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    assert issues == []


async def test_a_day_book_does_not_change_when_a_cheque_clears_later(client: AsyncClient) -> None:
    setup, owner, _, _, _, a = await _one(client)
    yesterday = school_today() - timedelta(days=1)
    chq = await _pay(
        client,
        owner,
        student_id=a["id"],
        amount=70_000,
        method="cheque",
        reference="4455",
        received_on=str(yesterday),
    )
    await _pay(
        client, owner, student_id=a["id"], amount=30_000, method="cash", received_on=str(yesterday)
    )

    async def book(on: Any) -> list[list[str]]:
        r = await client.get(
            f"{F}/reports/day-book",
            headers=owner,
            params={"school_id": str(setup.jaipur), "on": str(on)},
        )
        return _rows(r.text)

    before = await book(yesterday)
    assert float(before[-1][-1]) == 1_000.0  # the cheque counts the day it came in
    await client.post(f"{F}/payments/{chq['id']}/clear", headers=owner, json={})
    after = await book(yesterday)
    assert after[-1] == before[-1]
    today = await book(school_today())
    cleared = [r for r in today if r[0] == f"Cheque cleared {chq['receipt_number']}"]
    assert len(cleared) == 1
    assert float(today[-1][-1]) == 0.0  # shown, not added again
    coll = _rows(
        (
            await client.get(
                f"{F}/reports/collection",
                headers=owner,
                params={
                    "school_id": str(setup.jaipur),
                    "start": str(yesterday),
                    "end": str(school_today()),
                },
            )
        ).text
    )
    assert coll[0][-2:] == ["Cheques cleared (not in net)", "Net"]
    assert float(coll[-1][-1]) == 1_000.0
    assert float(coll[-1][-2]) == 700.0
    bounced = await client.post(f"{F}/payments/{chq['id']}/bounce", headers=owner)
    assert bounced.status_code == 200, bounced.text
    assert (await book(yesterday))[-1] == before[-1]
    assert float((await book(school_today()))[-1][-1]) == -700.0  # taken off the day it bounced
