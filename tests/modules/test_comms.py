from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.comms import adapters
from app.modules.comms.adapters import FAKE, MetaWhatsApp, SendError
from app.modules.comms.models import Message
from app.modules.comms.templates import Resolved
from tests.attendance_helpers import att_school, last_weekday, mark
from tests.comms_helpers import C, comms_on, guardian, run_events, setting, status_hook
from tests.identity_helpers import random_phone


@pytest.fixture(autouse=True)
def _clean_fake() -> None:
    FAKE.sent.clear()
    FAKE.fail_next.clear()


async def _messages(org_id) -> list[Message]:  # type: ignore[no-untyped-def]
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        return list((await db.execute(select(Message).order_by(Message.created_at))).scalars())


async def test_templates_keep_to_dlt_and_whatsapp_rules(client: AsyncClient) -> None:
    setup, owner, *_ = await att_school(client, pupils=1)
    await comms_on(client, owner, setup)
    no_dlt = await client.put(
        f"{C}/templates",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "key": "fee_due",
            "channel": "sms",
            "language": "en",
            "body": "Fee {{amount}} due",
        },
    )
    assert no_dlt.json()["error"]["code"] == "comms.dlt_required"
    too_many = await client.put(
        f"{C}/templates",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "key": "fee_due",
            "channel": "sms",
            "language": "en",
            "dlt_template_id": "1107160000000000001",
            "body": "{{a}} {{b}} {{c}} {{d}} {{e}} {{f}}",
        },
    )
    assert too_many.json()["error"]["code"] == "comms.sms_values"
    prev = (
        await client.post(
            f"{C}/templates/preview",
            headers=owner,
            json={
                "channel": "sms",
                "body": "Dear parent, {{student}} owes {{amount}}.",
                "values": {"student": "Asha"},
            },
        )
    ).json()
    assert prev["dlt_text"] == "Dear parent, {#var#} owes {#var#}."
    assert prev["missing"] == ["amount"]
    listed = (
        await client.get(f"{C}/templates", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()
    assert {(t["channel"], t["language"]) for t in listed["items"]} == {
        ("whatsapp", "hi"),
        ("whatsapp", "en"),
        ("sms", "hi"),
        ("sms", "en"),
    }
    sms_hi = next(t for t in listed["items"] if t["channel"] == "sms" and t["language"] == "hi")
    assert "{#var#}" in sms_hi["dlt_text"]
    assert any(b["key"] == "absence_alert" and b["language"] == "hi" for b in listed["built_in"])


async def test_hindi_whatsapp_absence_alert_falls_back_to_sms(client: AsyncClient) -> None:
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=2)
    await comms_on(client, owner, setup)
    phone = random_phone()
    await guardian(client, owner, kids[0], phone, "hi")
    day = last_weekday()
    await mark(client, th, sec, day, {kids[0]["id"]: "A"})
    assert await run_events(setup.org_id, "student.absent") == 1
    wa = (await _messages(setup.org_id))[0]
    assert (wa.channel, wa.language, wa.status) == ("whatsapp", "hi", "sent")
    assert "अनुपस्थित" in wa.body
    assert "Kid00" in wa.body
    assert FAKE.sent[0]["template"] == "absence_alert_hi"
    assert FAKE.sent[0]["to"].endswith(phone[-10:])
    # running the event again sends nothing more
    assert await run_events(setup.org_id, "student.absent") == 0
    # WhatsApp reports the message undeliverable; the alert goes again by SMS
    hook = f"{C}/webhooks/whatsapp/{setup.org_id}"
    body, headers = status_hook(wa.provider_id or "", "failed")
    bad = await client.post(
        hook, content=body, headers={**headers, "X-Hub-Signature-256": "sha256=00"}
    )
    assert bad.status_code == 401
    ok = await client.post(hook, content=body, headers=headers)
    assert ok.json() == {"updated": 1}
    msgs = await _messages(setup.org_id)
    assert [(m.channel, m.status) for m in msgs] == [("whatsapp", "failed"), ("sms", "sent")]
    assert msgs[1].fallback_of == msgs[0].id
    assert msgs[1].language == "hi"
    assert FAKE.sent[1]["template"] == "1107161234567890123"
    log = (
        await client.get(f"{C}/messages", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()["items"]
    assert {m["status"] for m in log} == {"failed", "sent"}
    assert "address" not in log[0]


async def test_undelivered_whatsapp_falls_back_after_the_wait(client: AsyncClient, app) -> None:  # type: ignore[no-untyped-def]
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=1)
    await comms_on(client, owner, setup)
    await guardian(client, owner, kids[0], random_phone(), "en")
    await mark(client, th, sec, last_weekday(), {kids[0]["id"]: "A"})
    await run_events(setup.org_id, "student.absent")
    wa = (await _messages(setup.org_id))[0]
    delivered, headers = status_hook(wa.provider_id or "", "delivered")
    from app.modules.comms.jobs import run_school_jobs

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(update(Message).values(sent_at=datetime.now(UTC) - timedelta(hours=1)))
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        from app.core.db.tenant import TenantContext, tenant_scope

        with tenant_scope(TenantContext(org_id=setup.org_id)):
            r = await run_school_jobs(db, app.state.registry, setup.org_id)
    assert r["fallbacks"] == 1
    msgs = await _messages(setup.org_id)
    assert [m.channel for m in msgs] == ["whatsapp", "sms"]
    # a late receipt still marks the WhatsApp message delivered
    await client.post(f"{C}/webhooks/whatsapp/{setup.org_id}", content=delivered, headers=headers)
    assert (await _messages(setup.org_id))[0].status == "delivered"


async def test_without_opt_in_sms_goes_and_corrections_cancel_held_alerts(
    client: AsyncClient,
    app,  # type: ignore[no-untyped-def]
) -> None:
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=2)
    await comms_on(client, owner, setup, quiet=True)
    # quiet all day, so the alert waits
    await setting(client, owner, setup.jaipur, "quiet_start", "00:00")
    await setting(client, owner, setup.jaipur, "quiet_end", "23:59")
    await guardian(client, owner, kids[0], random_phone(), "en", whatsapp=False)
    day = last_weekday()
    r = await mark(client, th, sec, day, {kids[0]["id"]: "A"})
    await run_events(setup.org_id, "student.absent")
    held = (await _messages(setup.org_id))[0]
    assert (held.channel, held.status) == ("sms", "held")
    assert FAKE.sent == []
    await mark(client, th, sec, day, {}, version=r.json()["version"])
    await run_events(setup.org_id, "student.absence_withdrawn")
    assert (await _messages(setup.org_id))[0].status == "cancelled"


async def test_cost_cap_skips_paid_channels(client: AsyncClient) -> None:
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=2)
    await comms_on(client, owner, setup)
    await setting(
        client,
        owner,
        setup.jaipur,
        "prices",
        {"push": 0, "email": 0, "sms": 25, "whatsapp_utility": 12, "whatsapp_marketing": 90},
    )
    await setting(client, owner, setup.jaipur, "monthly_cap", 20)
    await guardian(client, owner, kids[0], random_phone(), "en")
    await guardian(client, owner, kids[1], random_phone(), "en")
    await mark(client, th, sec, last_weekday(), {kids[0]["id"]: "A", kids[1]["id"]: "A"})
    await run_events(setup.org_id, "student.absent")
    msgs = await _messages(setup.org_id)
    assert sorted((m.channel, m.status, m.cost) for m in msgs) == [
        ("none", "skipped", 0),
        ("sms", "skipped", 0),
        ("whatsapp", "sent", 12),
        ("whatsapp", "skipped", 0),
    ]
    use = (
        await client.get(f"{C}/usage", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()
    assert (use["cost"], use["cap"], use["cap_reached"]) == (12, 20, False)


async def test_payment_receipt_reaches_the_fee_guardian(client: AsyncClient) -> None:
    from tests.fees_helpers import F, fee_school, kid

    setup, owner, year, secs, _, _ = await fee_school(client)
    await comms_on(client, owner, setup)
    await client.put(
        f"{C}/templates",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "key": "payment_receipt",
            "channel": "sms",
            "language": "en",
            "dlt_template_id": "1107160000000000077",
            "sender": "CLSHIV",
            "body": "Received {{amount}} for {{student}}, receipt {{receipt}}. - {{school}}",
        },
    )
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await guardian(client, owner, a, random_phone(), "en", whatsapp=False)
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    pay = (
        await client.post(
            f"{F}/payments",
            headers=owner,
            json={"student_id": a["id"], "amount": 150_000, "method": "cash"},
        )
    ).json()
    await run_events(setup.org_id, "fees.payment.received")
    m = (await _messages(setup.org_id))[0]
    assert (m.key, m.channel, m.status) == ("payment_receipt", "sms", "sent")
    assert pay["receipt_number"] in m.body
    assert "Rs 1,500.00" in m.body


async def test_meta_whatsapp_adapter_speaks_the_cloud_api() -> None:
    seen: list[httpx.Request] = []

    def answer(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if "fail" in req.url.path:
            return httpx.Response(400, json={"error": {"message": "bad number"}})
        return httpx.Response(200, json={"messages": [{"id": "wamid.ABC"}]})

    adapters.TRANSPORT = httpx.MockTransport(answer)
    try:
        meta = MetaWhatsApp("whatsapp", {"phone_number_id": "1234"}, {"access_token": "tok"})
        tpl = Resolved(
            "absence_alert",
            "whatsapp",
            "hi",
            None,
            "{{student}} आज {{date}} अनुपस्थित",
            whatsapp_name="absence_alert_hi",
        )
        pid = await meta.send("+919829012345", "x", tpl, {"student": "Asha", "date": "28/12/2026"})
        assert pid == "wamid.ABC"
        sent = __import__("json").loads(seen[0].content)
        assert seen[0].url.path == "/v21.0/1234/messages"
        assert seen[0].headers["authorization"] == "Bearer tok"
        assert sent["to"] == "919829012345"
        assert sent["template"]["language"] == {"code": "hi"}
        assert sent["template"]["components"][0]["parameters"] == [
            {"type": "text", "text": "Asha"},
            {"type": "text", "text": "28/12/2026"},
        ]
        with pytest.raises(SendError, match="400"):
            await MetaWhatsApp("whatsapp", {"phone_number_id": "fail"}, {"access_token": "t"}).send(
                "1", "x", tpl, {}
            )
    finally:
        adapters.TRANSPORT = None


async def test_webhook_subscription_check(client: AsyncClient) -> None:
    setup, owner, *_ = await att_school(client, pupils=1)
    await comms_on(client, owner, setup)
    url = f"{C}/webhooks/whatsapp/{setup.org_id}"
    ok = await client.get(
        url,
        params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "12345"},
    )
    assert ok.text == "12345"
    bad = await client.get(
        url, params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"}
    )
    assert bad.status_code == 404


async def test_fee_reminders_go_once_per_invoice(client: AsyncClient, app) -> None:  # type: ignore[no-untyped-def]
    from app.core.db.tenant import TenantContext, tenant_scope
    from app.modules.comms.events import fee_reminders
    from app.modules.fees.models import Invoice
    from tests.fees_helpers import F, fee_school, kid

    setup, owner, year, secs, _, _ = await fee_school(client)
    await comms_on(client, owner, setup)
    await client.put(
        f"{C}/templates",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "key": "fee_overdue",
            "channel": "sms",
            "language": "en",
            "dlt_template_id": "1107160000000000078",
            "sender": "CLSHIV",
            "body": "{{amount}} for {{student}} ({{label}}) was due on {{date}}. - {{school}}",
        },
    )
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await guardian(client, owner, a, random_phone(), "en", whatsapp=False)
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        due_on = (await db.execute(select(Invoice.due_on))).scalars().first()
    assert due_on is not None
    on = due_on + timedelta(days=7)
    for _ in range(2):
        async with unit_of_work() as db:
            await apply_tenant(db, setup.org_id)
            with tenant_scope(TenantContext(org_id=setup.org_id)):
                await fee_reminders(db, setup.jaipur, on, app.state.registry)
    msgs = await _messages(setup.org_id)
    assert [(m.key, m.channel, m.status) for m in msgs] == [("fee_overdue", "sms", "sent")]
    assert "Quarter 1" in msgs[0].body
