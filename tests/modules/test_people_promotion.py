"""End-of-year promotion: next grade by order, unplaced instead of passed out, results
respected, and early runs that keep pupils in this year until it ends."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from app.core.db.ids import uuid7
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.people.models import Enrolment
from tests.access_helpers import switch_on
from tests.people_helpers import A, P, add_student, school_year

REASON = "Results are out and the new year's rooms are ready"


async def _rolled(client: AsyncClient, h: dict[str, str], year: dict[str, Any]) -> str:
    r = await client.post(f"{A}/years/{year['id']}/rollover", headers=h, json={"dry_run": False})
    assert r.status_code == 200, r.text
    new_id: str = r.json()["new_year_id"]
    return new_id


async def _promote(
    client: AsyncClient, h: dict[str, str], year: dict[str, Any], **body: Any
) -> dict[str, Any]:
    r = await client.post(f"{P}/years/{year['id']}/promote", headers=h, json=body)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


async def _statuses(org_id: object, year_id: str) -> dict[str, str]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)  # type: ignore[arg-type]
        rows = await db.execute(
            select(Enrolment.student_id, Enrolment.status).where(Enrolment.year_id == year_id)
        )
        return {str(s): st for s, st in rows.all()}


def _in_last_month(monkeypatch: pytest.MonkeyPatch, year: dict[str, Any]) -> None:
    """Make today fall in the year's last month, as the people module sees it."""
    from app.modules.people import leaving

    end = date.fromisoformat(str(year["end_date"]))

    class LastMonth(date):
        @classmethod
        def today(cls) -> "LastMonth":
            d = end - timedelta(days=2)
            return cls(d.year, d.month, d.day)

    monkeypatch.setattr(leaving, "date", LastMonth)


async def test_a_school_opening_class_7_next_year(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client, grades=("5", "6"), sections=1)
    six = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Meera")
    five = await add_student(client, owner, setup.jaipur, secs["Class 5 A"]["id"], "Neel")
    # Before the rollover: a preview of what it and the promotion will do.
    preview = await _promote(client, owner, year)
    assert preview["to_year_id"] is None
    assert preview["counts"]["passed_out"] == 0
    assert (preview["counts"]["promoted"], preview["counts"]["unplaced"]) == (1, 1)
    by_grade = {c["from_grade"]: c for c in preview["classes"]}
    assert (by_grade["6"]["to"], by_grade["6"]["leaves"], by_grade["6"]["unplaced"]) == (
        None,
        False,
        1,
    )
    assert by_grade["5"]["to"] == "Class 6"
    roll = (await client.post(f"{A}/years/{year['id']}/rollover", headers=owner, json={})).json()
    six_row = next(p for p in roll["promotion"] if p["from_grade"] == "6")
    assert (six_row["leaves"], six_row["unplaced"]) == (False, True)

    new_id = await _rolled(client, owner, year)
    dry = await _promote(client, owner, year)
    assert dry["to_year_id"] == new_id
    assert (dry["counts"]["passed_out"], dry["counts"]["unplaced"]) == (0, 1)
    assert dry["unplaced"][0]["student_id"] == six["id"]

    # The school adds class 7 to the new year; class 6 now moves up into it.
    seven = await client.post(
        f"{A}/classes", headers=owner, json={"year_id": new_id, "grade_level": "7"}
    )
    assert seven.status_code == 201, seven.text
    sec = await client.post(
        f"{A}/sections", headers=owner, json={"class_id": seven.json()["id"], "name": "A"}
    )
    assert sec.status_code == 201, sec.text
    real = await _promote(client, owner, year, dry_run=False, early_reason=REASON)
    assert (real["counts"]["promoted"], real["counts"]["unplaced"]) == (2, 0)
    moved = (
        await client.get(f"{P}/students", headers=owner, params={"year_id": new_id, "q": "meera"})
    ).json()["items"][0]
    assert moved["section_id"] == sec.json()["id"]
    assert (await client.get(f"{P}/students/{six['id']}", headers=owner)).json()[
        "status"
    ] == "enrolled"
    assert five["id"] in await _statuses(setup.org_id, new_id)


async def test_a_missing_map_row_or_class_never_passes_pupils_out(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client, grades=("5", "6"), sections=1)
    await add_student(client, owner, setup.jaipur, secs["Class 5 A"]["id"], "Neel")
    await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Meera")
    new_id = await _rolled(client, owner, year)
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(
            text("DELETE FROM promotion_map WHERE from_class_id = :c"),
            {"c": secs["Class 5 A"]["class_id"]},
        )
    dry = await _promote(client, owner, year)
    assert (dry["counts"]["promoted"], dry["counts"]["passed_out"]) == (1, 0)  # by grade order
    # Class 6 is taken out of the new year: its map rows go with it (cascade).
    tree = (await client.get(f"{A}/structure", headers=owner, params={"year_id": new_id})).json()
    new_six = next(c for c in tree["classes"] if c["grade_level"] == "6")
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(text("DELETE FROM section WHERE class_id = :c"), {"c": new_six["id"]})
        await db.execute(text("DELETE FROM school_class WHERE id = :c"), {"c": new_six["id"]})
    dry = await _promote(client, owner, year)
    assert dry["counts"]["passed_out"] == 0
    assert dry["counts"]["unplaced"] == 2
    assert {u["why"] for u in dry["unplaced"]} == {"no class for the next grade in the new year"}


async def test_the_schools_last_class_passes_out_at_the_years_end(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup, owner, year, secs = await school_year(client, grades=("7", "8"), sections=1)
    r = await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={
            "module": "people",
            "key": "last_class",
            "value": "8",
            "school_id": str(setup.jaipur),
        },
    )
    assert r.status_code == 200, r.text
    eighth = await add_student(client, owner, setup.jaipur, secs["Class 8 A"]["id"], "Ravi")
    seventh = await add_student(client, owner, setup.jaipur, secs["Class 7 A"]["id"], "Sara")
    new_id = await _rolled(client, owner, year)
    _in_last_month(monkeypatch, year)
    dry = await _promote(client, owner, year)
    assert dry["early"] is False
    assert (dry["counts"]["passed_out"], dry["counts"]["promoted"]) == (1, 1)
    real = await _promote(client, owner, year, dry_run=False)  # no reason needed now
    assert real["counts"] == dry["counts"]
    gone = (await client.get(f"{P}/students/{eighth['id']}", headers=owner)).json()
    assert gone["status"] == "passed_out"
    assert (await _statuses(setup.org_id, str(year["id"])))[seventh["id"]] == "promoted"
    assert seventh["id"] in await _statuses(setup.org_id, new_id)


async def test_failed_pupils_are_held_back_unless_staff_choose(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client, grades=("6", "7"), sections=1)
    await switch_on(setup.org_id, setup.jaipur, "exams")
    fail = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Tanu")
    ok = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Uma")
    from app.modules.exams.models import AssessmentPlan, ExamResult, GradeScale

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        scale = GradeScale(id=uuid7(), org_id=setup.org_id, name="Marks", bands=[])
        plan = AssessmentPlan(
            id=uuid7(),
            org_id=setup.org_id,
            school_id=setup.jaipur,
            year_id=uuid.UUID(str(year["id"])),
            class_id=uuid.UUID(secs["Class 6 A"]["class_id"]),
            name="Annual",
            scale_id=scale.id,
            published_at=datetime.now(UTC),
        )
        db.add(scale)
        await db.flush()
        db.add(plan)
        await db.flush()
        for kid, result in ((fail, "fail"), (ok, "pass")):
            db.add(
                ExamResult(
                    id=uuid7(),
                    org_id=setup.org_id,
                    school_id=setup.jaipur,
                    plan_id=plan.id,
                    student_id=uuid.UUID(kid["id"]),
                    section_id=uuid.UUID(secs["Class 6 A"]["id"]),
                    subjects=[],
                    result=result,
                    computed_at=datetime.now(UTC),
                    published=True,
                )
            )
    new_id = await _rolled(client, owner, year)
    dry = await _promote(client, owner, year)
    assert [h["student_id"] for h in dry["held_back"]] == [fail["id"]]
    assert (dry["counts"]["promoted"], dry["counts"]["detained"], dry["counts"]["held_back"]) == (
        1,
        1,
        1,
    )
    anyway = [fail["enrolment"]["id"]]
    chosen = await _promote(client, owner, year, promote_anyway=anyway)
    assert (chosen["counts"]["promoted"], chosen["counts"]["held_back"]) == (2, 0)
    await _promote(client, owner, year, dry_run=False, promote_anyway=anyway, early_reason=REASON)
    tree = (await client.get(f"{A}/structure", headers=owner, params={"year_id": new_id})).json()
    seven = next(s["id"] for c in tree["classes"] if c["grade_level"] == "7" for s in c["sections"])
    tanu = (
        await client.get(f"{P}/students", headers=owner, params={"year_id": new_id, "q": "tanu"})
    ).json()["items"][0]
    assert tanu["section_id"] == seven
    events = (
        await client.get(
            "/api/v1/audit/events", headers=owner, params={"action": "people.year.promoted"}
        )
    ).json()["items"]
    changes = events[0]["changes"]
    assert changes["promoted_despite_fail"] == anyway
    assert changes["early_reason"] == REASON


async def test_an_early_run_keeps_pupils_in_this_year_until_it_ends(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup, owner, year, secs = await school_year(client, grades=("1", "2"), sections=1)
    one = await add_student(client, owner, setup.jaipur, secs["Class 1 A"]["id"], "Asha")
    two = await add_student(client, owner, setup.jaipur, secs["Class 2 A"]["id"], "Dia")
    new_id = await _rolled(client, owner, year)
    leaving = [secs["Class 2 A"]["class_id"]]
    refused = await client.post(
        f"{P}/years/{year['id']}/promote",
        headers=owner,
        json={"dry_run": False, "leaving_class_ids": leaving},
    )
    assert refused.json()["error"]["code"] == "people.promote_early"
    assert "runs_from" in refused.json()["error"]["details"]
    await _promote(
        client, owner, year, dry_run=False, leaving_class_ids=leaving, early_reason=REASON
    )
    # Still in this year's classes, so invoices, notices and counts still find them.
    now = await _statuses(setup.org_id, str(year["id"]))
    assert now == {one["id"]: "active", two["id"]: "active"}
    listed = (
        await client.get(f"{P}/students", headers=owner, params={"year_id": year["id"]})
    ).json()["items"]
    assert {s["id"] for s in listed} == {one["id"], two["id"]}
    assert one["id"] in await _statuses(setup.org_id, new_id)
    assert (await client.get(f"{P}/students/{two['id']}", headers=owner)).json()[
        "status"
    ] == "enrolled"

    _in_last_month(monkeypatch, year)
    done = await _promote(client, owner, year, dry_run=False, leaving_class_ids=leaving)
    assert (done["counts"]["finished"], done["counts"]["passed_out"]) == (1, 1)
    after = await _statuses(setup.org_id, str(year["id"]))
    assert after == {one["id"]: "promoted", two["id"]: "passed_out"}
    assert (await client.get(f"{P}/students/{two['id']}", headers=owner)).json()[
        "status"
    ] == "passed_out"
