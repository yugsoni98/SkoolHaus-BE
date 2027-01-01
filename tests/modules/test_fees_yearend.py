import time
from datetime import date, timedelta

from httpx import AsyncClient
from sqlalchemy import select

from app.core.clock import school_today
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.fees.gateway import Credentials, Fake
from app.modules.fees.models import GatewayOrder, ReconIssue
from tests.academic_helpers import make_year
from tests.fees_helpers import F, fee_school, kid, staff
from tests.people_helpers import P

CREDS = Credentials("rzp_test_key", "secret_test_key", "whsec_test_123456")


async def _due(client: AsyncClient, h: dict[str, str], sid: str) -> int:
    return int((await client.get(f"{F}/students/{sid}/account", headers=h)).json()["balance"])


async def test_tc_waits_for_dues_unless_a_reason_is_given(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    await client.post(
        f"{P}/students/{a['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Pune"},
    )
    url = f"{P}/students/{a['id']}/transfer-certificate"
    blocked = await client.post(url, headers=owner, json={"dues_cleared": True})
    assert blocked.json()["error"]["code"] == "people.tc_dues_open"
    due = blocked.json()["error"]["details"]["open_dues"]
    assert due == await _due(client, owner, a["id"])
    await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": a["id"], "amount": due - 100, "method": "cash"},
    )
    still = await client.post(url, headers=owner, json={})
    assert still.json()["error"]["details"]["open_dues"] == 100
    tc = await client.post(
        url, headers=owner, json={"dues_override_reason": "Rs 1 left; principal waived it"}
    )
    assert tc.status_code == 201, tc.text
    assert tc.json()["fields"]["all_dues_paid"] == "no"


async def test_tc_is_issued_once_dues_are_paid(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    due = await _due(client, owner, a["id"])
    await client.post(
        f"{F}/payments",
        headers=owner,
        json={"student_id": a["id"], "amount": due, "method": "cash"},
    )
    await client.post(
        f"{P}/students/{a['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Pune"},
    )
    tc = await client.post(f"{P}/students/{a['id']}/transfer-certificate", headers=owner, json={})
    assert tc.status_code == 201, tc.text
    assert tc.json()["fields"]["all_dues_paid"] == "yes"


async def test_dues_carry_into_the_next_year(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    due = await _due(client, owner, a["id"])
    nxt = await make_year(
        client, owner, setup.jaipur, date.fromisoformat(year["end_date"]) + timedelta(days=1)
    )
    url = f"{F}/years/{year['id']}/carry-forward"
    dry = (await client.post(url, headers=owner, params={"to_year_id": nxt["id"]})).json()
    assert (dry["invoices"], dry["students"], dry["amount"]) == (1, 1, due)
    real = (
        await client.post(url, headers=owner, params={"to_year_id": nxt["id"], "dry_run": "false"})
    ).json()
    assert real["invoices"] == 1
    again = (
        await client.post(url, headers=owner, params={"to_year_id": nxt["id"], "dry_run": "false"})
    ).json()
    assert (again["invoices"], again["already_carried"]) == (0, 1)
    back = await client.post(
        f"{F}/years/{nxt['id']}/carry-forward", headers=owner, params={"to_year_id": year["id"]}
    )
    assert back.json()["error"]["code"] == "fees.carry_target"
    acc = (await client.get(f"{F}/students/{a['id']}/account", headers=owner)).json()
    assert acc["invoices"][0]["carried_to_year_id"] == nxt["id"]
    assert acc["balance"] == due  # nothing in the ledger moved


async def test_reconciliation_recovers_a_missed_webhook(client: AsyncClient, app) -> None:  # type: ignore[no-untyped-def]
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    await client.put(
        f"{F}/gateway-account",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "provider": "fake",
            "key_id": CREDS.key_id,
            "key_secret": CREDS.key_secret,
            "webhook_secret": CREDS.webhook_secret,
        },
    )
    order = (
        await client.post(
            f"{F}/online/orders", headers=owner, json={"student_id": a["id"], "amount": 10_000}
        )
    ).json()
    today = school_today()
    noon = int(time.mktime(today.timetuple())) + 12 * 3600
    Fake(CREDS).capture(order["provider_order_id"], noon)  # paid, but no webhook arrives
    stray = await Fake(CREDS).create_order(700, "x", {})
    Fake(CREDS).capture(stray, noon)
    accountant = await staff(setup, "accountant")
    r = await client.post(
        f"{F}/reconcile",
        headers=accountant,
        params={"school_id": str(setup.jaipur), "on": str(today)},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["recovered"] == 1
    assert out["errors"] == []
    issues = (
        await client.get(
            f"{F}/recon-issues", headers=accountant, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    assert sorted(i["kind"] for i in issues) == ["missed_webhook", "unknown_order"]
    again = (
        await client.post(
            f"{F}/reconcile",
            headers=accountant,
            params={"school_id": str(setup.jaipur), "on": str(today)},
        )
    ).json()
    assert again["recovered"] == 0
    assert (
        len(
            (
                await client.get(
                    f"{F}/recon-issues", headers=accountant, params={"school_id": str(setup.jaipur)}
                )
            ).json()["items"]
        )
        == 2
    )
    first = issues[0]["id"]
    done = await client.post(
        f"{F}/recon-issues/{first}/resolve",
        headers=accountant,
        json={"resolution": "Checked with the bank statement"},
    )
    assert done.json()["resolved"] is True
    acc = (await client.get(f"{F}/students/{a['id']}/account", headers=owner)).json()
    assert acc["payments"][0]["method"] == "online"

    # the nightly job runs the same check for yesterday, and marks old orders expired
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.core.config import get_settings
    from app.modules.fees.reconcile import late_fees_nightly, nightly

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        o = (await db.execute(select(GatewayOrder))).scalars().first()
        assert o is not None
        o.status = "created"
        o.expires_at = datetime.now(UTC) - timedelta(days=1)
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        assert await nightly(sessions, app.state.registry) >= 1
        assert await late_fees_nightly(sessions) == 0
    finally:
        await engine.dispose()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        statuses = set((await db.execute(select(GatewayOrder.status))).scalars())
        assert "expired" in statuses
        assert (await db.execute(select(ReconIssue))).scalars().first() is not None
