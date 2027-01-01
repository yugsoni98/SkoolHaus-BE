"""Fee reminders catch up after a missed night, and SMS values stay inside DLT's rules."""

from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.modules.comms.adapters import FAKE, sms_parts
from app.modules.comms.models import Message
from app.modules.comms.templates import SMS_MAX_VALUE, render, sms_value
from tests.comms_helpers import C, comms_on, guardian
from tests.fees_helpers import F, fee_school, kid
from tests.identity_helpers import random_phone


@pytest.fixture(autouse=True)
def _clean_fake() -> None:
    FAKE.sent.clear()
    FAKE.fail_next.clear()


def test_long_sms_values_are_cut_with_plain_dots() -> None:
    name = "Shri Saraswati Vidya Mandir Senior Secondary School"
    cut = sms_value(name)
    assert len(cut) <= SMS_MAX_VALUE
    assert cut.endswith("...")
    assert all(ord(c) < 128 for c in cut)
    assert sms_value("Term 1 … tuition") == "Term 1 ... tuition"
    assert sms_value("two\nlines") == "two lines"
    text = render("Dear parent, fee due at {{school}}.", {"school": name}, "sms")
    assert all(ord(c) < 128 for c in text)  # still a plain SMS, matching the DLT template
    assert sms_parts(text) == 1
    # other channels keep the whole value
    assert name in render("{{school}}", {"school": name}, "whatsapp")


async def _template(client: AsyncClient, owner: dict[str, str], setup, key: str) -> None:  # type: ignore[no-untyped-def]
    r = await client.put(
        f"{C}/templates",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "key": key,
            "channel": "sms",
            "language": "en",
            "dlt_template_id": "1107160000000000078",
            "sender": "SKOOLH",
            "body": "{{amount}} for {{student}} ({{label}}), due {{date}}. - {{school}}",
        },
    )
    assert r.status_code == 200, r.text


async def test_a_missed_night_doesnt_skip_fee_reminders(client: AsyncClient, app) -> None:  # type: ignore[no-untyped-def]
    from app.modules.comms.events import fee_reminders
    from app.modules.fees.models import Invoice

    setup, owner, year, secs, _, _ = await fee_school(client)
    await comms_on(client, owner, setup)
    for key in ("fee_due", "fee_overdue"):
        await _template(client, owner, setup, key)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await guardian(client, owner, a, random_phone(), "en", whatsapp=False)
    r = await client.post(
        f"{F}/invoices/generate",
        headers=owner,
        params={"year_id": year["id"], "dry_run": "false", "up_to": year["end_date"]},
    )
    assert r.status_code == 200, r.text
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        dues = sorted((await db.execute(select(Invoice.due_on))).scalars())

    async def run(on: date) -> list[Message]:
        async with unit_of_work() as db:
            await apply_tenant(db, setup.org_id)
            with tenant_scope(TenantContext(org_id=setup.org_id)):
                await fee_reminders(db, setup.jaipur, on, app.state.registry)
        async with unit_of_work() as db:
            await apply_tenant(db, setup.org_id)
            return list((await db.execute(select(Message).order_by(Message.created_at))).scalars())

    # The first quarter is overdue by a week on dues[0] + 7, but the job didn't run until
    # two days later: the reminder still goes, once.
    msgs = await run(dues[0] + timedelta(days=9))
    assert [(m.key, m.status) for m in msgs] == [("fee_overdue", "sent")]
    msgs = await run(dues[0] + timedelta(days=10))
    assert len(msgs) == 1
    # The second quarter's "due soon" was for three days before; the job runs the day before.
    msgs = await run(dues[1] - timedelta(days=1))
    assert [m.key for m in msgs] == ["fee_overdue", "fee_due"]
    assert "Quarter 2" in msgs[1].body
    msgs = await run(dues[1])
    assert len(msgs) == 2
    # Long past the window, nothing new is sent for the old quarter.
    assert len(await run(dues[0] + timedelta(days=40))) == 2
