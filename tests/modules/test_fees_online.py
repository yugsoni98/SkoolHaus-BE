import json
import time
import uuid

import httpx
import pytest
from httpx import AsyncClient

from app.modules.fees import gateway
from app.modules.fees.gateway import Credentials, Fake, GatewayError, Razorpay
from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P

SECRET = "whsec_test_123456"
CREDS = Credentials("rzp_test_key", "secret_test_key", SECRET)


async def _online(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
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
    assert "secret" not in json.dumps(r.json()).replace('"secrets": "saved"', "")
    return setup, owner, a, r.json()["webhook_path"]


async def _balance(client: AsyncClient, h: dict[str, str], sid: str) -> int:
    return int((await client.get(f"{F}/students/{sid}/account", headers=h)).json()["balance"])


async def test_parent_pays_online_and_the_webhook_records_it_once(client: AsyncClient) -> None:
    setup, owner, a, hook = await _online(client)
    mother = await client.post(
        f"{P}/students/{a['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    gid = mother.json()["items"][0]["id"]
    inv = await client.post(f"{P}/guardians/{gid}/invite", headers=owner)
    parent = bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))
    mine = (await client.get("/api/v1/me/fees", headers=parent)).json()["items"]
    assert [m["student_id"] for m in mine] == [a["id"]]
    due = mine[0]["balance"]
    too_much = await client.post(
        "/api/v1/me/fees/orders", headers=parent, json={"student_id": a["id"], "amount": due + 1}
    )
    assert too_much.json()["error"]["code"] == "fees.more_than_due"
    order = (
        await client.post("/api/v1/me/fees/orders", headers=parent, json={"student_id": a["id"]})
    ).json()
    assert order["amount"] == due
    assert order["key_id"] == CREDS.key_id
    other = await client.post(
        "/api/v1/me/fees/orders", headers=parent, json={"student_id": str(uuid.uuid4())}
    )
    assert other.status_code == 404

    body, headers = Fake(CREDS).capture(order["provider_order_id"], int(time.time()))
    forged = await client.post(
        hook, content=body, headers={**headers, "X-Razorpay-Signature": gateway.sign("wrong", body)}
    )
    assert forged.status_code == 401
    assert await _balance(client, owner, a["id"]) == due
    ok = await client.post(hook, content=body, headers=headers)
    assert ok.json() == {"status": "recorded"}
    again = await client.post(hook, content=body, headers=headers)
    assert again.json() == {"status": "duplicate"}
    replay = await client.post(
        hook, content=body, headers={**headers, "X-Razorpay-Event-Id": "evt_other"}
    )
    assert replay.json() == {"status": "already_recorded"}
    assert await _balance(client, owner, a["id"]) == 0
    mine = (await client.get("/api/v1/me/fees", headers=parent)).json()["items"][0]
    assert mine["payments"][0]["method"] == "online"
    assert mine["invoices"][0]["status"] == "paid"


async def test_unknown_order_and_short_payment_raise_issues(client: AsyncClient) -> None:
    setup, owner, a, hook = await _online(client)
    fake = Fake(CREDS)
    stray = await fake.create_order(500, "x", {})
    body, headers = fake.capture(stray, int(time.time()))
    assert (await client.post(hook, content=body, headers=headers)).json() == {
        "status": "unknown_order"
    }
    order = (
        await client.post(
            f"{F}/online/orders", headers=owner, json={"student_id": a["id"], "amount": 100_000}
        )
    ).json()
    body, headers = fake.capture(order["provider_order_id"], int(time.time()), amount=90_000)
    assert (await client.post(hook, content=body, headers=headers)).json() == {"status": "recorded"}
    from sqlalchemy import select

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.fees.models import ReconIssue

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        kinds = sorted((await db.execute(select(ReconIssue.kind))).scalars())
    assert kinds == ["amount_mismatch", "unknown_order"]


async def test_refunds_online_and_at_the_counter(client: AsyncClient) -> None:
    setup, owner, a, hook = await _online(client)
    accountant = await staff(setup, "accountant")
    desk = await staff(setup, "front_desk")
    due = await _balance(client, owner, a["id"])
    order = (
        await client.post(f"{F}/online/orders", headers=owner, json={"student_id": a["id"]})
    ).json()
    body, headers = Fake(CREDS).capture(order["provider_order_id"], int(time.time()))
    await client.post(hook, content=body, headers=headers)
    pay = (await client.get(f"{F}/students/{a['id']}/account", headers=owner)).json()["payments"][0]
    assert (
        await client.post(
            f"{F}/payments/{pay['id']}/refund",
            headers=desk,
            json={"amount": 100, "reason": "Paid twice"},
        )
    ).status_code == 403
    over = await client.post(
        f"{F}/payments/{pay['id']}/refund",
        headers=accountant,
        json={"amount": due + 1, "reason": "Too much"},
    )
    assert over.json()["error"]["code"] == "fees.refund_amount"
    r = await client.post(
        f"{F}/payments/{pay['id']}/refund",
        headers=accountant,
        json={"amount": 50_000, "reason": "Transport not used"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending"
    assert await _balance(client, owner, a["id"]) == 50_000
    refund_id = next(iter(gateway.FAKE.refunds.values()))
    done = Fake(CREDS).event(
        "refund.processed",
        {
            "refund": {
                "entity": {"id": next(k for k, v in gateway.FAKE.refunds.items() if v is refund_id)}
            }
        },
        int(time.time()),
    )
    assert (await client.post(hook, content=done[0], headers=done[1])).json() == {
        "status": "refund_updated"
    }
    listed = (
        await client.get(f"{F}/refunds", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()["items"]
    assert listed[0]["status"] == "done"
    cash = (
        await client.post(
            f"{F}/payments",
            headers=desk,
            json={"student_id": a["id"], "amount": 80_000, "method": "cash"},
        )
    ).json()
    full = await client.post(
        f"{F}/payments/{cash['id']}/refund",
        headers=accountant,
        json={"amount": 80_000, "reason": "Wrong child"},
    )
    assert full.json()["status"] == "done"
    assert (await client.get(f"{F}/payments/{cash['id']}", headers=owner)).json()[
        "status"
    ] == "refunded"
    assert await _balance(client, owner, a["id"]) == 50_000

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.fees.ledger import trial_balance

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        tb = await trial_balance(db, setup.jaipur)
    assert sum(tb.values()) == 0
    assert tb["cash"] == 0


async def test_razorpay_adapter_speaks_the_api() -> None:
    seen: list[httpx.Request] = []

    def answer(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path == "/v1/orders":
            return httpx.Response(200, json={"id": "order_ABC", "amount": 1000})
        if req.url.path.endswith("/refund"):
            return httpx.Response(200, json={"id": "rfnd_XYZ"})
        if req.url.path == "/v1/payments":
            return httpx.Response(200, json={"items": [{"id": "pay_1"}]})
        return httpx.Response(400, json={"error": {"description": "bad request"}})

    gateway.TRANSPORT = httpx.MockTransport(answer)
    try:
        rz = Razorpay(CREDS)
        assert await rz.create_order(1000, "r1", {"order": "x"}) == "order_ABC"
        assert json.loads(seen[0].content) == {
            "amount": 1000,
            "currency": "INR",
            "receipt": "r1",
            "notes": {"order": "x"},
        }
        assert seen[0].headers["authorization"].startswith("Basic ")
        assert await rz.refund("pay_1", 500, {}) == "rfnd_XYZ"
        assert seen[1].url.path == "/v1/payments/pay_1/refund"
        assert await rz.payments_between(1, 2) == [{"id": "pay_1"}]
        with pytest.raises(GatewayError, match="400"):
            await rz._call("GET", "/nothing")
    finally:
        gateway.TRANSPORT = None
    body = b'{"event":"payment.captured"}'
    assert gateway.signature_ok(SECRET, body, gateway.sign(SECRET, body))
    assert not gateway.signature_ok(SECRET, body, None)
    assert not gateway.signature_ok(SECRET, body + b" ", gateway.sign(SECRET, body))
