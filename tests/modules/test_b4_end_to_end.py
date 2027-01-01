"""One school's term of fees, end to end, as the office and a parent would go through it."""

import csv
import io
import time
import uuid

from httpx import AsyncClient

from app.core.clock import school_today
from app.core.csvout import safe_cell, to_csv
from app.modules.fees.gateway import Credentials, Fake
from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P

CREDS = Credentials("rzp_test_key", "secret_test_key", "whsec_test_123456")


def _rows(r) -> list[list[str]]:  # type: ignore[no-untyped-def]
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))


def test_csv_cells_cannot_run_formulas() -> None:
    assert safe_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert safe_cell("@SUM(A1)") == "'@SUM(A1)"
    assert safe_cell("-2+3+cmd|' /C calc'!A0") == "'-2+3+cmd|' /C calc'!A0"
    assert safe_cell("+91 98290 12345") == "+91 98290 12345"
    assert safe_cell("-250.00") == "-250.00"
    assert to_csv(["a"], [["=1+1"]]).splitlines()[1] == "'=1+1"


async def test_a_term_of_fees(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(
        client, late={"grace_days": 5, "kind": "flat", "amount": 10_000, "cap": 10_000}
    )
    asha = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    bela = await kid(client, owner, setup, secs["Class 2 A"]["id"], "Bela")
    ravi = await kid(client, owner, setup, secs["Class 1 B"]["id"], "Ravi", rte=True)
    mother = (
        await client.post(
            f"{P}/students/{asha['id']}/guardians",
            headers=owner,
            json={
                "relation": "mother",
                "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
            },
        )
    ).json()["items"][0]
    await client.post(
        f"{P}/students/{bela['id']}/guardians",
        headers=owner,
        json={"relation": "mother", "guardian_id": mother["id"]},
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
    hook = f"/api/v1/fees/webhooks/fake/{setup.org_id}"

    # The accountant issues the first quarter and late fees fall due.
    accountant = await staff(setup, "accountant")
    gen = await client.post(
        f"{F}/invoices/generate",
        headers=accountant,
        params={"year_id": year["id"], "dry_run": "false"},
    )
    assert gen.json()["invoices"] == 3
    await client.post(
        f"{F}/late-fees/run", headers=accountant, params={"school_id": str(setup.jaipur)}
    )

    async def bal(sid: str) -> int:
        return int(
            (await client.get(f"{F}/students/{sid}/account", headers=owner)).json()["balance"]
        )

    # Bela's mother pays her daughter's dues online from the parent app.
    parent = bearer(
        await token_for(
            setup.org_id,
            uuid.UUID(
                (await client.post(f"{P}/guardians/{mother['id']}/invite", headers=owner)).json()[
                    "account_id"
                ]
            ),
        )
    )
    order = (
        await client.post("/api/v1/me/fees/orders", headers=parent, json={"student_id": bela["id"]})
    ).json()
    body, headers = Fake(CREDS).capture(order["provider_order_id"], int(time.time()))
    assert (await client.post(hook, content=body, headers=headers)).json()["status"] == "recorded"
    assert await bal(bela["id"]) == 0

    # At the counter, Asha's dues by cheque, which bounces, and then in cash.
    desk = await staff(setup, "front_desk")
    due_asha = await bal(asha["id"])
    chq = (
        await client.post(
            f"{F}/payments",
            headers=desk,
            json={
                "student_id": asha["id"],
                "amount": due_asha,
                "method": "cheque",
                "reference": "445566",
            },
        )
    ).json()
    await client.post(f"{F}/payments/{chq['id']}/clear", headers=desk, json={})
    await client.post(f"{F}/payments/{chq['id']}/bounce", headers=accountant)
    assert await bal(asha["id"]) == due_asha
    cash = (
        await client.post(
            f"{F}/payments",
            headers=desk,
            json={
                "student_id": asha["id"],
                "amount": due_asha - 50_000,
                "method": "cash",
                "payer_name": "Neha Rao",
            },
        )
    ).json()
    assert await bal(asha["id"]) == 50_000

    # The day's reports.
    today = str(school_today())
    book = _rows(
        await client.get(
            f"{F}/reports/day-book",
            headers=accountant,
            params={"school_id": str(setup.jaipur), "on": today},
        )
    )
    assert book[0][0] == "Receipt"
    receipts = {r[0]: r for r in book[1:]}
    assert receipts[cash["receipt_number"]][7] == f"{(due_asha - 50_000) / 100:.2f}"
    assert receipts[chq["receipt_number"]][6] == "bounced"
    assert book[-1][0] == "Total"
    coll = _rows(
        await client.get(
            f"{F}/reports/collection",
            headers=accountant,
            params={"school_id": str(setup.jaipur), "start": today, "end": today},
        )
    )
    assert coll[-1][0] == "Total"
    assert float(coll[-1][-1]) == float(book[-1][-1])
    late = _rows(
        await client.get(
            f"{F}/reports/defaulters", headers=accountant, params={"school_id": str(setup.jaipur)}
        )
    )
    names = [r[0] for r in late[1:]]
    assert names == ["Ravi Sharma", "Asha Sharma"]  # Ravi's transport fee is the larger
    assert "Bela Sharma" not in names
    assert late[1][4] == ""  # an accountant can't see guardians' phone numbers
    rte = _rows(
        await client.get(
            f"{F}/reports/rte-claim", headers=accountant, params={"year_id": year["id"]}
        )
    )
    assert [r[0] for r in rte[1:-1]] == ["Ravi Sharma"]
    desk_report = await client.get(
        f"{F}/reports/defaulters", headers=desk, params={"school_id": str(setup.jaipur)}
    )
    assert desk_report.status_code == 403

    # The books balance.
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.fees.ledger import trial_balance

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        tb = await trial_balance(db, setup.jaipur)
    assert sum(tb.values()) == 0
    owed = sum([await bal(s["id"]) for s in (asha, bela, ravi)])
    assert tb["receivable"] == owed
