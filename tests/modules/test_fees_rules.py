"""Fee rules: exact instalment splits, pupils who change class, the order concessions are
taken in and the RTE claim."""

import csv
import io
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from httpx import AsyncClient

from app.core.clock import school_today
from app.modules.fees.concessions import apply_lines
from app.modules.fees.invoices import split
from app.modules.fees.models import Concession
from tests.access_helpers import switch_on
from tests.fees_helpers import F, fee_school, kid
from tests.people_helpers import P, school_year


def _c(code: str, kind: str, value: int, heads: list[str]) -> Concession:
    return Concession(code=code, kind=kind, value=value, head_kinds=heads)


async def _setting(client: AsyncClient, owner: dict[str, str], setup, key: str, value: Any) -> None:  # type: ignore[no-untyped-def]
    r = await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={"module": "fees", "key": key, "value": value, "school_id": str(setup.jaipur)},
    )
    assert r.status_code == 200, r.text


async def _account(client: AsyncClient, h: dict[str, str], sid: str) -> dict[str, Any]:
    r = await client.get(f"{F}/students/{sid}/account", headers=h)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


async def _generate(client: AsyncClient, owner: dict[str, str], year: dict[str, Any]) -> None:
    r = await client.post(
        f"{F}/invoices/generate",
        headers=owner,
        params={"year_id": year["id"], "dry_run": "false", "up_to": year["end_date"]},
    )
    assert r.status_code == 200, r.text


# Instalments ------------------------------------------------------------------------------


def test_weights_split_a_fee_exactly_into_equal_months() -> None:
    parts = split(1_000_000, [1] * 12, False)
    assert sum(parts) == 1_000_000
    assert parts[0] == 83_337
    assert set(parts[1:]) == {83_333}
    assert split(4_800_000, [25, 25, 25, 25], False) == [1_200_000] * 4
    assert split(1_000, [40, 30, 30], False) == [400, 300, 300]


async def _structure(
    client: AsyncClient,
    owner: dict[str, str],
    year: dict[str, Any],
    name: str,
    grades: list[str],
    heads: dict[str, str],
    instalments: list[dict[str, Any]],
) -> dict[str, Any]:
    r = await client.post(
        f"{F}/structures",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": name,
            "grade_levels": grades,
            "lines": [{"head_id": heads["TUI"], "amount": 1_200_000}],
            "instalments": instalments,
        },
    )
    assert r.status_code == 201, r.text
    ok = await client.post(
        f"{F}/structures/{r.json()['id']}/approve",
        headers=owner,
        json={"approval_reference": f"SLFC/{name}"},
    )
    assert ok.status_code == 200, ok.text
    out: dict[str, Any] = ok.json()
    return out


async def _school_with_heads(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, year, secs = await school_year(client, grades=("1", "2"))
    await switch_on(setup.org_id, setup.jaipur, "fees")
    owner = {**owner, "X-School-Id": str(setup.jaipur)}
    r = await client.post(
        f"{F}/heads",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "TUI",
            "name": {"en": "Tuition"},
            "kind": "tuition",
        },
    )
    assert r.status_code == 201, r.text
    return setup, owner, year, secs, {"TUI": r.json()["id"]}


def _months(year: dict[str, Any], n: int) -> list[date]:
    start = date.fromisoformat(year["start_date"])
    return [start + timedelta(days=27 * k) for k in range(n)]


async def test_a_structure_in_twelve_equal_months(client: AsyncClient) -> None:
    setup, owner, year, secs, heads = await _school_with_heads(client)
    months = _months(year, 12)
    bad = await client.post(
        f"{F}/structures",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": "Monthly",
            "grade_levels": ["1"],
            "lines": [{"head_id": heads["TUI"], "amount": 1_200_000}],
            "instalments": [
                {"label": "M1", "due_on": str(months[0]), "percent": 50},
                {"label": "M2", "due_on": str(months[1]), "weight": 1},
            ],
        },
    )
    assert bad.json()["error"]["code"] == "fees.instalment_share"
    st = await _structure(
        client,
        owner,
        year,
        "Monthly",
        ["1"],
        heads,
        [{"label": f"Month {n}", "due_on": str(d), "weight": 1} for n, d in enumerate(months, 1)],
    )
    assert st["split"] == "weight"
    assert {i["weight"] for i in st["instalments"]} == {1}
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await _generate(client, owner, year)
    invs = (await _account(client, owner, a["id"]))["invoices"]
    assert len(invs) == 12
    assert sum(i["gross"] for i in invs) == 1_200_000
    assert {i["gross"] for i in invs} == {100_000}


# A pupil who changes class ---------------------------------------------------------------


async def test_a_pupil_who_changes_class_is_not_billed_twice(client: AsyncClient) -> None:
    setup, owner, year, secs, heads = await _school_with_heads(client)
    q = _months(year, 12)[::3]  # four quarters for class 1
    await _structure(
        client,
        owner,
        year,
        "Class 1",
        ["1"],
        heads,
        [{"label": f"Q{n}", "due_on": str(d), "percent": 25} for n, d in enumerate(q, 1)],
    )
    months = _months(year, 12)  # twelve months for class 2
    await _structure(
        client,
        owner,
        year,
        "Class 2",
        ["2"],
        heads,
        [{"label": f"M{n}", "due_on": str(d), "weight": 1} for n, d in enumerate(months, 1)],
    )
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    # The first two quarters are billed in class 1.
    r = await client.post(
        f"{F}/invoices/generate",
        headers=owner,
        params={"year_id": year["id"], "dry_run": "false", "up_to": str(q[1])},
    )
    assert r.json()["invoices"] == 2
    enrol = (
        await client.get(
            f"{P}/enrolments", headers=owner, params={"section_id": secs["Class 1 A"]["id"]}
        )
    ).json()["items"][0]
    moved = await client.patch(
        f"{P}/enrolments/{enrol['id']}",
        headers=owner,
        json={"section_id": secs["Class 2 A"]["id"], "move_on": str(school_today())},
    )
    assert moved.status_code == 200, moved.text
    await _generate(client, owner, year)
    invs = (await _account(client, owner, a["id"]))["invoices"]
    # Quarters 1 and 2 cover months 1 to 6; class 2 bills months 7 to 12 only.
    assert [i["label"] for i in invs] == ["Q1", "Q2", "M7", "M8", "M9", "M10", "M11", "M12"]
    assert sum(i["gross"] for i in invs) == 1_200_000


# Concessions ------------------------------------------------------------------------------


def test_percent_concessions_in_the_schools_order_or_on_the_full_fee() -> None:
    sib = _c("SIB", "percent", 10, ["tuition"])
    staff = _c("STAFF", "percent", 20, ["tuition"])
    rte = _c("RTE", "percent", 100, ["tuition"])
    merit = _c("MERIT", "percent", 10, ["tuition"])

    def taken(out: list[tuple[int, list[tuple[str, int]]]]) -> list[tuple[str, int]]:
        return out[0][1]

    # one after another, by code unless the school sets an order
    assert taken(apply_lines([(1_000, "tuition")], [staff, sib])) == [("SIB", 100), ("STAFF", 180)]
    assert taken(apply_lines([(1_000, "tuition")], [staff, sib], order=["STAFF"])) == [
        ("STAFF", 200),
        ("SIB", 80),
    ]
    # each on the full fee
    assert taken(apply_lines([(1_000, "tuition")], [staff, sib], mode="on_gross")) == [
        ("SIB", 100),
        ("STAFF", 200),
    ]
    # the RTE waiver always comes first, whatever the codes sort as
    assert taken(apply_lines([(1_000, "tuition")], [merit, rte])) == [("RTE", 1_000)]
    # a yearly fixed amount spread by the instalment's weight
    fixed = _c("BUS", "amount", 120_000, ["tuition"])
    out = apply_lines([(50_000, "tuition")], [fixed], Fraction(1, 12))
    assert out[0][1] == [("BUS", 10_000)]


async def test_the_concession_order_setting_reaches_invoices(client: AsyncClient) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    ids = {}
    for code, value in (("SIB", 10), ("STAFF", 20)):
        c = await client.post(
            f"{F}/concessions",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "code": code,
                "name": code,
                "kind": "percent",
                "value": value,
                "head_kinds": ["tuition"],
                "needs_approval": False,
            },
        )
        ids[code] = c.json()["id"]
    await _setting(client, owner, setup, "concession_mode", "on_gross")
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    for code in ids:
        r = await client.post(
            f"{F}/student-concessions",
            headers=owner,
            json={
                "student_id": a["id"],
                "concession_id": ids[code],
                "year_id": year["id"],
                "reason": "Sibling and staff ward",
            },
        )
        assert r.status_code == 201, r.text
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    first = (await _account(client, owner, a["id"]))["invoices"][0]
    tui = next(ln for ln in first["lines"] if ln["head"] == "TUI")
    assert tui["concession"] == tui["gross"] * 30 // 100  # 10% and 20% of the full fee


# RTE claim ------------------------------------------------------------------------------


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


async def test_the_rte_claim_counts_only_the_rte_part_and_the_state_cap(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs, _, _ = await fee_school(client)
    c = await client.post(
        f"{F}/concessions",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "code": "MERIT",
            "name": "Merit",
            "kind": "percent",
            "value": 10,
            "head_kinds": ["tuition", "transport"],
            "needs_approval": False,
        },
    )
    ravi = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Ravi", rte=True)
    await client.post(
        f"{F}/student-concessions",
        headers=owner,
        json={
            "student_id": ravi["id"],
            "concession_id": c.json()["id"],
            "year_id": year["id"],
            "reason": "Top of the class",
        },
    )
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    first = (await _account(client, owner, ravi["id"]))["invoices"][0]
    by_head = {ln["head"]: ln for ln in first["lines"]}
    # RTE waives tuition in full; merit only reaches transport, which RTE doesn't cover.
    assert by_head["TUI"]["concessions"] == ["RTE"]
    assert by_head["TRN"]["concessions"] == ["MERIT"]
    claim = _rows(
        (
            await client.get(
                f"{F}/reports/rte-claim", headers=owner, params={"year_id": year["id"]}
            )
        ).text
    )
    header, row = claim[0], claim[1]
    assert header[-2:] == ["Waived (Rs)", "Claim (Rs)"]
    waived = sum(ln["concession"] for ln in first["lines"] if "RTE" in ln["concessions"])
    assert waived == by_head["TUI"]["gross"] + by_head["ADM"]["gross"]
    assert float(row[-2]) == waived / 100  # the merit discount on transport isn't claimed
    await _setting(client, owner, setup, "rte_claim_cap_per_child", 500_000)
    capped = _rows(
        (
            await client.get(
                f"{F}/reports/rte-claim", headers=owner, params={"year_id": year["id"]}
            )
        ).text
    )
    assert float(capped[1][-2]) == waived / 100
    assert float(capped[1][-1]) == 5_000.0
