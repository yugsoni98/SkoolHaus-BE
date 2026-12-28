from datetime import date

import pytest
from httpx import AsyncClient

from app.modules.fees.invoices import late_amount, split
from app.modules.fees.models import LateFeeRule
from tests.fees_helpers import F, fee_school, kid, staff


def test_split_keeps_every_paise() -> None:
    assert split(1_200_001, [25, 25, 25, 25], False) == [300_001, 300_000, 300_000, 300_000]
    assert split(500_000, [25, 25, 25, 25], True) == [500_000, 0, 0, 0]
    assert sum(split(999_999, [33, 33, 34], False)) == 999_999


def test_late_fee_rules() -> None:
    per_day = LateFeeRule(grace_days=5, kind="per_day", amount=1000, cap=20000)
    due = date(2026, 7, 10)
    assert late_amount(per_day, due, date(2026, 7, 15)) == 0
    assert late_amount(per_day, due, date(2026, 7, 18)) == 3000
    assert late_amount(per_day, due, date(2026, 9, 1)) == 20000
    flat = LateFeeRule(grace_days=0, kind="flat", amount=10000, cap=10000)
    assert late_amount(flat, due, date(2026, 7, 11)) == 10000


async def test_structures_are_locked_once_approved(client: AsyncClient) -> None:
    setup, owner, year, _, heads, st = await fee_school(client, approve=False)
    assert st["total"] == 6_500_001
    assert st["status"] == "draft"
    body = {
        "year_id": year["id"],
        "name": "Primary 2026",
        "grade_levels": ["1"],
        "lines": [{"head_id": heads["TUI"], "amount": 100}],
        "instalments": [{"label": "All", "due_on": year["start_date"], "percent": 90}],
    }
    bad = await client.put(f"{F}/structures/{st['id']}", headers=owner, json=body)
    assert bad.json()["error"]["code"] == "fees.instalment_total"
    accountant = await staff(setup, "accountant")
    assert (
        await client.post(
            f"{F}/structures/{st['id']}/approve",
            headers=accountant,
            json={"approval_reference": "x" * 5},
        )
    ).status_code == 403
    ok = await client.post(
        f"{F}/structures/{st['id']}/approve",
        headers=owner,
        json={"approval_reference": "SLFC/2026/04"},
    )
    assert ok.json()["status"] == "approved"
    body["instalments"][0]["percent"] = 100
    locked = await client.put(f"{F}/structures/{st['id']}", headers=owner, json=body)
    assert locked.json()["error"]["code"] == "fees.structure_locked"
    other = await client.post(f"{F}/structures", headers=owner, json={**body, "name": "Dup"})
    dup = await client.post(
        f"{F}/structures/{other.json()['id']}/approve",
        headers=owner,
        json={"approval_reference": "SLFC/2026/05"},
    )
    assert dup.json()["error"]["code"] == "fees.structure_overlap"


async def test_invoices_concessions_and_the_ledger(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    b = await kid(client, owner, setup, secs["Class 2 A"]["id"], "Bilal", rte=True)
    c = await kid(client, owner, setup, secs["Class 1 B"]["id"], "Chirag")
    con = await client.post(
        f"{F}/concessions",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "STAFF",
            "name": "Staff ward",
            "kind": "percent",
            "value": 50,
            "head_kinds": ["tuition"],
        },
    )
    accountant = await staff(setup, "accountant")
    asked = await client.post(
        f"{F}/student-concessions",
        headers=accountant,
        json={
            "student_id": c["id"],
            "concession_id": con.json()["id"],
            "year_id": year["id"],
            "reason": "Mother teaches here",
        },
    )
    assert asked.json()["status"] == "pending"
    self_ok = await client.post(
        f"{F}/student-concessions/{asked.json()['id']}/decide",
        headers=accountant,
        json={"approve": True},
    )
    assert self_ok.status_code == 403
    decided = await client.post(
        f"{F}/student-concessions/{asked.json()['id']}/decide",
        headers=owner,
        json={"approve": True, "note": "Checked"},
    )
    assert decided.json()["status"] == "approved"

    url = f"{F}/invoices/generate"
    dry = (await client.post(url, headers=owner, params={"year_id": year["id"]})).json()
    assert dry["invoices"] == 3  # only the first quarter is due within 30 days
    real = (
        await client.post(url, headers=owner, params={"year_id": year["id"], "dry_run": "false"})
    ).json()
    assert real["invoices"] == 3
    again = (
        await client.post(url, headers=owner, params={"year_id": year["id"], "dry_run": "false"})
    ).json()
    assert (again["invoices"], again["already_issued"]) == (0, 3)

    acc_a = (await client.get(f"{F}/students/{a['id']}/account", headers=owner)).json()
    q1 = acc_a["invoices"][0]
    assert q1["gross"] == 1_200_000 + 500_000 + 300_001
    assert q1["due"] == q1["gross"]
    assert acc_a["balance"] == q1["due"]
    acc_b = (await client.get(f"{F}/students/{b['id']}/account", headers=owner)).json()
    rte_q1 = acc_b["invoices"][0]
    assert rte_q1["concession"] == 1_200_000 + 500_000  # tuition and admission waived
    assert rte_q1["due"] == 300_001  # transport is still charged
    acc_c = (await client.get(f"{F}/students/{c['id']}/account", headers=owner)).json()
    assert acc_c["invoices"][0]["concession"] == 600_000

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.fees.ledger import trial_balance

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        tb = await trial_balance(db, setup.jaipur)
        assert sum(tb.values()) == 0
        assert tb["receivable"] == sum(x["invoices"][0]["due"] for x in (acc_a, acc_b, acc_c))
        from sqlalchemy import text

        with pytest.raises(Exception, match="append-only"):
            await db.execute(text("UPDATE journal_line SET debit = debit + 1"))


async def test_late_fees_run_once_a_day(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(
        client, late={"grace_days": 5, "kind": "per_day", "amount": 1000, "cap": 10000}
    )
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"])
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    run = await client.post(
        f"{F}/late-fees/run", headers=owner, params={"school_id": str(setup.jaipur)}
    )
    assert run.json()["invoices_changed"] == 1
    again = await client.post(
        f"{F}/late-fees/run", headers=owner, params={"school_id": str(setup.jaipur)}
    )
    assert again.json()["invoices_changed"] == 0
    acc = (await client.get(f"{F}/students/{a['id']}/account", headers=owner)).json()
    assert acc["invoices"][0]["late_fee"] == 10000  # 15 days late, capped at Rs 100
