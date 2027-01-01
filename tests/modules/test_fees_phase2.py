"""Phase 2: no 500-row cap, bank statement matching, test checkout and UPI AutoPay."""

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from app.core.clock import school_today
from app.modules.fees import online
from tests.fees_helpers import F, fee_school, kid
from tests.identity_helpers import bearer, random_phone, token_for
from tests.modules.test_fees_online import _balance, _online
from tests.people_helpers import P

ME = "/api/v1/me/fees"


async def _parent(client: AsyncClient, setup, owner, a):  # type: ignore[no-untyped-def]
    g = await client.post(
        f"{P}/students/{a['id']}/guardians",
        headers=owner,
        json={
            "relation": "father",
            "guardian": {"first_name": "Ravi", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    inv = await client.post(f"{P}/guardians/{g.json()['items'][0]['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def test_lists_page_past_any_cap_and_totals_come_from_the_database(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    for name in ("Bina", "Chand"):
        await kid(client, owner, setup, secs["Class 1 A"]["id"], name)
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    sid = str(setup.jaipur)
    first = (
        await client.get(f"{F}/invoices", headers=owner, params={"school_id": sid, "limit": 1})
    ).json()
    assert len(first["items"]) == 1
    assert first["next_cursor"]
    seen = [first["items"][0]["id"]]
    cur = first["next_cursor"]
    while cur:
        page = (
            await client.get(
                f"{F}/invoices", headers=owner, params={"school_id": sid, "limit": 1, "cursor": cur}
            )
        ).json()
        seen += [i["id"] for i in page["items"]]
        cur = page["next_cursor"]
    every = (await client.get(f"{F}/invoices", headers=owner, params={"school_id": sid})).json()
    assert sorted(seen) == sorted(i["id"] for i in every["items"])
    assert every["next_cursor"] is None
    too_big = await client.get(
        f"{F}/invoices", headers=owner, params={"school_id": sid, "limit": 999}
    )
    assert too_big.status_code == 422

    totals = (
        await client.get(f"{F}/student-totals", headers=owner, params={"school_id": sid})
    ).json()
    assert len(totals["items"]) == 3
    row = next(t for t in totals["items"] if t["student_id"] == a["id"])
    assert row["due"] == await _balance(client, owner, a["id"])
    assert row["paid"] == 0
    assert row["billed"] == sum(
        i["gross"] - i["concession"] + i["late_fee"]
        for i in every["items"]
        if i["student_id"] == a["id"]
    )
    months = (
        await client.get(
            f"{F}/due-by-month",
            headers=owner,
            params={"school_id": sid, "start": "2020-01-01", "end": "2021-12-31"},
        )
    ).json()["items"]
    assert months == []  # nothing billed back then
    bad = await client.get(
        f"{F}/due-by-month",
        headers=owner,
        params={"school_id": sid, "start": "2027-01-01", "end": "2026-01-01"},
    )
    assert bad.json()["error"]["code"] == "fees.range"


async def test_bank_statement_pairs_lines_with_receipts(client: AsyncClient) -> None:
    setup, owner, a, _ = await _online(client)
    b = a
    today = school_today()
    chq = (
        await client.post(
            f"{F}/payments",
            headers=owner,
            json={
                "student_id": a["id"],
                "amount": 250_000,
                "method": "cheque",
                "reference": "004512",
            },
        )
    ).json()
    upi = (
        await client.post(
            f"{F}/payments",
            headers=owner,
            json={
                "student_id": b["id"],
                "amount": 120_000,
                "method": "upi",
                "reference": "UTR998877",
            },
        )
    ).json()
    card = (
        await client.post(
            f"{F}/payments",
            headers=owner,
            json={"student_id": b["id"], "amount": 30_000, "method": "card", "reference": "AUTH55"},
        )
    ).json()
    d = today.strftime("%d/%m/%Y")
    csv = (
        "Account Statement,,,,,\n"
        "Account No,XXXX1234,,,,\n"
        ",,,,,\n"
        "Txn Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
        f'{d},CLG CHQ DEP,000000004512,,"2,500.00",10000\n'
        f"{d},UPI/CR/RAVI,,,1200.00,11200\n"
        f"{d},NEFT FROM UNKNOWN,,,777.00,11977\n"
        f"{d},BANK CHARGES,,59.00,,11918\n"
        ",Closing total,,,,\n"
    )
    r = await client.post(
        f"{F}/bank-statement/match",
        headers={**owner, "Content-Type": "text/csv"},
        params={"school_id": str(setup.jaipur)},
        content=csv.encode(),
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["credits"], out["matched"], out["likely"], out["unmatched"], out["debits"]) == (
        3,
        1,
        1,
        1,
        1,
    )
    by = {ln["text"]: ln for ln in out["lines"]}
    assert by["CLG CHQ DEP"]["result"] == "matched"
    assert by["CLG CHQ DEP"]["payment"]["id"] == chq["id"]
    assert by["CLG CHQ DEP"]["can_clear"]
    assert by["UPI/CR/RAVI"]["result"] == "likely"
    assert by["UPI/CR/RAVI"]["payment"]["id"] == upi["id"]
    assert by["NEFT FROM UNKNOWN"]["payment"] is None
    assert [p["id"] for p in out["receipts_not_in_statement"]] == [card["id"]]

    junk = await client.post(
        f"{F}/bank-statement/match",
        headers={**owner, "Content-Type": "text/csv"},
        params={"school_id": str(setup.jaipur)},
        content=b"hello,world\n1,2\n",
    )
    assert junk.json()["error"]["code"] == "fees.statement_columns"
    other = await client.post(
        f"{F}/bank-statement/match",
        headers={**owner, "Content-Type": "text/csv"},
        params={"school_id": str(uuid.uuid4())},
        content=csv.encode(),
    )
    # A school that isn't the organisation's own is refused outright, so another school's
    # receipts can never pair with this statement.
    assert other.status_code == 404, other.text


async def test_test_checkout_records_the_receipt_once(client: AsyncClient) -> None:
    setup, owner, a, _ = await _online(client)
    parent = await _parent(client, setup, owner, a)
    due = await _balance(client, owner, a["id"])
    order = (await client.post(f"{ME}/orders", headers=parent, json={"student_id": a["id"]})).json()
    paid = await client.post(f"{ME}/orders/{order['order_id']}/test-pay", headers=parent)
    assert paid.json() == {"status": "recorded"}, paid.text
    assert await _balance(client, owner, a["id"]) == 0
    assert due > 0
    again = await client.post(f"{ME}/orders/{order['order_id']}/test-pay", headers=parent)
    assert again.json()["error"]["code"] == "fees.order_ended"
    stranger = await client.post(f"{ME}/orders/{order['order_id']}/test-pay", headers=owner)
    assert stranger.status_code in (403, 404)


async def test_autopay_tells_a_day_ahead_then_charges_once(client: AsyncClient) -> None:
    setup, owner, a, _ = await _online(client)
    parent = await _parent(client, setup, owner, a)
    due = await _balance(client, owner, a["id"])
    day = school_today() + timedelta(days=3)
    while day.day > 28:
        day += timedelta(days=1)
    cap = min(due, 1_000_000)
    over = await client.post(
        f"{ME}/mandates",
        headers=parent,
        json={"student_id": a["id"], "max_amount": 1_600_000, "charge_day": day.day},
    )
    assert over.json()["error"]["code"] == "fees.autopay_cap"
    m = (
        await client.post(
            f"{ME}/mandates",
            headers=parent,
            json={"student_id": a["id"], "max_amount": cap, "charge_day": day.day},
        )
    ).json()
    assert m["status"] == "pending"
    assert m["test_mode"]
    twice = await client.post(
        f"{ME}/mandates",
        headers=parent,
        json={"student_id": a["id"], "max_amount": cap, "charge_day": 5},
    )
    assert twice.json()["error"]["code"] == "fees.mandate_exists"
    run = f"{F}/autopay/run"
    q = {"school_id": str(setup.jaipur), "dry_run": "false"}
    # Not approved yet: nothing happens.
    r = (
        await client.post(
            run, headers=owner, params={**q, "on": (day - timedelta(days=1)).isoformat()}
        )
    ).json()
    assert r["notices"] == []
    assert r["charges"] == []
    m = (await client.post(f"{ME}/mandates/{m['id']}/test-approve", headers=parent)).json()
    assert m["status"] == "active"

    eve = (day - timedelta(days=1)).isoformat()
    dry = (await client.post(run, headers=owner, params={**q, "on": eve, "dry_run": "true"})).json()
    assert [n["amount"] for n in dry["notices"]] == [cap]
    told = (await client.post(run, headers=owner, params={**q, "on": eve})).json()
    assert told["notices"][0]["on"] == day.isoformat()
    mine = (await client.get(f"{ME}/mandates", headers=parent)).json()["items"]
    assert mine[0]["next_notice"] == {"on": day.isoformat(), "amount": cap}
    again = (await client.post(run, headers=owner, params={**q, "on": eve})).json()
    assert again["notices"] == []  # told once

    charged = (await client.post(run, headers=owner, params={**q, "on": day.isoformat()})).json()
    assert charged["charges"] == [
        {"mandate_id": m["id"], "student_id": a["id"], "amount": cap, "result": "recorded"}
    ]
    assert await _balance(client, owner, a["id"]) == due - cap
    once = (await client.post(run, headers=owner, params={**q, "on": day.isoformat()})).json()
    assert once["charges"] == []
    staff_view = (
        await client.get(f"{F}/mandates", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()["items"]
    assert staff_view[0]["last_result"] == "recorded"

    gone = (await client.post(f"{ME}/mandates/{m['id']}/cancel", headers=parent)).json()
    assert gone["status"] == "cancelled"
    assert (await client.get(f"{ME}/mandates", headers=parent)).json()["items"] == []


async def test_fake_provider_is_refused_on_a_live_system(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup, owner, _a, _ = await _online(client)
    monkeypatch.setattr(online, "get_settings", lambda: SimpleNamespace(is_deployed=True))
    r = await client.put(
        f"{F}/gateway-account",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "provider": "fake",
            "key_id": "rzp_test_key",
            "key_secret": "secret_test_key",
            "webhook_secret": "whsec_test_123456",
        },
    )
    assert r.json()["error"]["code"] == "fees.provider"
