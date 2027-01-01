"""Who gets results (pupils in the section on the plan's last day), publishing every section
or the chosen ones, the school's best-of-five and grace rules, and report-card attendance."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from httpx import AsyncClient

from app.core.clock import school_today
from tests.access_helpers import make_member, switch_on
from tests.attendance_helpers import last_weekday, mark
from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import P, add_student


async def _joined_early(org_id: uuid.UUID, student_ids: list[str], on: date) -> None:
    """Test pupils are admitted today; move the admission back so they can leave earlier."""
    from sqlalchemy import update

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import TenantContext, tenant_scope
    from app.modules.people.models import Student

    with tenant_scope(TenantContext(org_id=org_id)):
        async with unit_of_work() as db:
            await db.execute(
                update(Student)
                .where(Student.id.in_([uuid.UUID(x) for x in student_ids]))
                .values(admission_date=on)
            )


def _pct(x: int) -> list[str]:
    """Theory of 80 and internal of 20 marks that make x percent."""
    return [str(Decimal(x) * Decimal("0.8")), str(Decimal(x) * Decimal("0.2"))]


async def _marks(
    client: AsyncClient,
    s: SimpleNamespace,
    p: dict[str, Any],
    percents: dict[str, list[int]],
    section: str | None = None,
    approver: dict[str, str] | None = None,
) -> None:
    """Fills and approves both components of each subject: percents[subject][pupil]."""
    comp = {c["code"]: c["id"] for c in p["components"]}
    view = SimpleNamespace(**{**vars(s), "sec": section or s.sec})
    for subj, row in percents.items():
        for code, i in (("TH", 0), ("IA", 1)):
            sh = await fill(client, s.owner, view, comp[code], subj, [_pct(x)[i] for x in row])
            r = await client.post(
                f"{X}/sheets/{sh['id']}/approve", headers=approver or s.class_teacher
            )
            assert r.status_code == 200, r.text


async def _leave(client: AsyncClient, s: SimpleNamespace, kid: dict[str, Any], on: date) -> None:
    r = await client.post(
        f"{P}/students/{kid['id']}/leave",
        headers=s.owner,
        json={"on": str(on), "reason": "Family moved away"},
    )
    assert r.status_code == 200, r.text


async def test_a_pupil_who_leaves_after_the_exams_keeps_results(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    today = school_today()
    await _joined_early(
        s.setup.org_id, [k["id"] for k in s.kids], date.fromisoformat(s.year["start_date"])
    )
    ends = today - timedelta(days=5)
    p = (
        await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s, ends_on=str(ends)))
    ).json()
    assert p["ends_on"] == str(ends)
    # the pupil leaves after the finals, before the marks are in and worked out
    await _leave(client, s, s.kids[2], today - timedelta(days=2))
    await _marks(client, s, p, {subj: [70, 60, 50] for subj in s.subjects})
    u = f"{X}/plans/{p['id']}"
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).json()["counts"] == {
        "pass": 3
    }
    assert (await client.post(f"{u}/publish", headers=s.owner)).json() == {"published": 3}
    pdf = await client.get(f"{u}/students/{s.kids[2]['id']}/report-card.pdf", headers=s.owner)
    assert pdf.status_code == 200
    assert b"50.00%" in pdf.content

    # the last day can't fall outside the year, and doesn't change under published results
    bad = await client.patch(u, headers=s.owner, json={"ends_on": "2001-01-01"})
    assert bad.status_code == 409
    assert bad.json()["error"]["code"] == "exams.published"


async def test_results_left_from_a_pupil_who_left_are_removed(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    today = school_today()
    await _joined_early(
        s.setup.org_id, [k["id"] for k in s.kids], date.fromisoformat(s.year["start_date"])
    )
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    u = f"{X}/plans/{p['id']}"
    r = await client.patch(u, headers=s.owner, json={"ends_on": "2001-01-01"})
    assert r.json()["error"]["code"] == "exams.ends_on"
    await _marks(client, s, p, {subj: [70, 60, 50] for subj in s.subjects})
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).json()["counts"] == {
        "pass": 3
    }
    # a pupil leaves before the exams' last day: they sat no finals, so no result
    await _leave(client, s, s.kids[1], today - timedelta(days=3))
    r = await client.patch(u, headers=s.owner, json={"ends_on": str(today - timedelta(days=1))})
    assert r.status_code == 200, r.text
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).json()["counts"] == {
        "pass": 2
    }
    got = (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
    assert {x["student_id"] for x in got} == {s.kids[0]["id"], s.kids[2]["id"]}
    assert (await client.post(f"{u}/publish", headers=s.owner)).json() == {"published": 2}


async def test_publishing_is_every_section_or_the_ones_chosen(client: AsyncClient) -> None:
    s = await exam_school(client, 2)
    b = s.secs["Class 6 B"]["id"]
    other = await add_student(
        client,
        s.owner,
        s.setup.jaipur,
        b,
        "Bina",
        "Rao",
        enrolment={"section_id": b, "joined_on": s.year["start_date"]},
    )
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    u = f"{X}/plans/{p['id']}"
    nothing = await client.post(f"{u}/publish", headers=s.owner)
    assert nothing.json()["error"]["code"] == "exams.no_results"
    await _marks(client, s, p, {subj: [70, 60] for subj in s.subjects})
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).json()["counts"] == {
        "pass": 2,
        "incomplete": 1,
    }
    # all or nothing: 6 B isn't ready, so nothing is published, and the refusal says why
    whole = await client.post(f"{u}/publish", headers=s.owner)
    assert whole.status_code == 409
    err = whole.json()["error"]
    assert err["code"] == "exams.incomplete"
    assert [(x["section_id"], x["incomplete"]) for x in err["details"]["sections"]] == [(b, 1)]
    assert (await client.get(f"{u}/results", headers=s.owner)).json()["items"][0][
        "published"
    ] is False
    ready = (await client.get(f"{u}/readiness", headers=s.owner)).json()["sections"]
    assert [(x["section_id"], x["ready"]) for x in ready] == [(s.sec, True), (b, False)]

    # or publish 6 A on its own, recorded as a choice
    one = await client.post(f"{u}/publish", headers=s.owner, json={"section_ids": [s.sec]})
    assert one.json() == {"published": 2}
    plan = (await client.get(u, headers=s.owner)).json()
    assert (plan["published"], plan["published_sections"]) == (True, [s.sec])
    ev = await client.get(
        "/api/v1/audit/events",
        headers=s.owner,
        params={"target_type": "assessment_plan", "target_id": p["id"]},
    )
    row = next(e for e in ev.json()["items"] if e["action"] == "exams.results.published")
    assert row["changes"]["sections"] == [s.sec]
    assert (row["changes"]["chosen"], row["changes"]["partial"]) == (True, True)
    twice = await client.post(f"{u}/publish", headers=s.owner, json={"section_ids": [s.sec]})
    assert twice.json()["error"]["code"] == "exams.already_published"

    # 6 A stays as published; 6 B can still be worked on
    blocked = await client.post(f"{u}/compute", headers=s.owner, json={"section_id": s.sec})
    assert blocked.json()["error"]["code"] == "exams.published"
    assert (await client.post(f"{u}/compute", headers=s.owner, json={"section_id": b})).json() == {
        "counts": {"incomplete": 1}
    }
    rest = await client.post(f"{u}/publish", headers=s.owner)
    assert [x["section_id"] for x in rest.json()["error"]["details"]["sections"]] == [b]
    head = bearer(
        await token_for(
            s.setup.org_id, await make_member(s.setup, "principal", "schools", [s.setup.jaipur])
        ),
        s.setup.jaipur,
    )
    await _marks(client, s, p, {subj: [55] for subj in s.subjects}, section=b, approver=head)
    assert (await client.post(f"{u}/compute", headers=s.owner, json={"section_id": b})).json() == {
        "counts": {"pass": 1}
    }
    assert (await client.post(f"{u}/publish", headers=s.owner)).json() == {"published": 1}
    plan = (await client.get(u, headers=s.owner)).json()
    assert sorted(plan["published_sections"]) == sorted([s.sec, b])
    res = (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
    assert {x["student_id"] for x in res if x["published"]} == {
        s.kids[0]["id"],
        s.kids[1]["id"],
        other["id"],
    }
    back = await client.post(f"{u}/unpublish", headers=s.owner, json={"reason": "Recheck"})
    assert back.json() == {"unpublished": 3}
    assert (await client.get(u, headers=s.owner)).json()["published_sections"] == []


async def _settings(client: AsyncClient, s: SimpleNamespace, **kw: Any) -> dict[str, Any]:
    r = await client.put(
        f"{X}/settings", headers=s.owner, json={"school_id": str(s.setup.jaipur), **kw}
    )
    assert r.status_code == 200, r.text
    return dict(r.json())


async def test_best_of_five_and_grace_are_the_schools_choice(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    third = next(ln for ln in s.plan_lines if ln["requirement"] == "elective")
    r = await client.put(
        f"{P}/enrolments/{s.kids[0]['enrolment']['id']}/electives",
        headers=s.owner,
        json={"class_subject_ids": [third["id"]]},
    )
    assert r.status_code == 200, r.text
    got = (
        await client.get(
            f"{X}/settings", headers=s.owner, params={"school_id": str(s.setup.jaipur)}
        )
    ).json()
    assert (got["best_of_five"], got["grace_marks"]) == (False, False)
    # a class teacher can't change the school's exam rules
    nope = await client.put(
        f"{X}/settings",
        headers=s.class_teacher,
        json={"school_id": str(s.setup.jaipur), "grace_marks": True},
    )
    assert nope.status_code in (403, 404)

    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    e, h, maths, sci, sst = s.subjects
    # kid 0 takes six subjects and fails maths; kid 1 is 2 marks short in science;
    # kid 2 is 7 marks short in science
    await _marks(
        client,
        s,
        p,
        {
            e: [90, 60, 60],
            h: [60, 60, 60],
            maths: [20, 60, 60],
            sci: [80, 31, 26],
            sst: [85, 60, 60],
        },
    )
    await _marks(client, s, p, {third["subject_id"]: [70]})
    u = f"{X}/plans/{p['id']}"

    async def results() -> dict[str, dict[str, Any]]:
        r = await client.post(f"{u}/compute", headers=s.owner, json={})
        assert r.status_code == 200, r.text
        items = (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
        return {x["student_id"]: x for x in items}

    k0, k1, k2 = (k["id"] for k in s.kids)
    off = await results()
    assert [off[k]["result"] for k in (k0, k1, k2)] == ["supplementary"] * 3

    await _settings(client, s, best_of_five=True, best_of_five_grades=["6"], grace_marks=True)
    on = await results()
    assert (on[k0]["result"], on[k0]["percent"]) == ("pass", "77.00")
    out = [x for x in on[k0]["subjects"] if x.get("left_out")]
    assert [x["percent"] for x in out] == ["20.00"]
    assert on[k0]["left_out"] == [out[0]["subject"]]
    assert on[k1]["result"] == "pass"
    assert list(on[k1]["grace"].values()) == [2]
    assert on[k2]["result"] == "supplementary"  # 7 marks short is more than 5
    assert on[k2]["grace"] == {}
    ev = await client.get(
        "/api/v1/audit/events",
        headers=s.owner,
        params={"target_type": "assessment_plan", "target_id": p["id"]},
    )
    row = next(e for e in ev.json()["items"] if e["action"] == "exams.grace.given")
    assert [x["student_id"] for x in row["changes"]["pupils"]] == [k1]
    assert row["changes"]["max_marks"] == 5
    pdf = await client.get(f"{u}/students/{k1}/report-card.pdf", headers=s.owner)
    assert b"passed with 2 grace marks" in pdf.content
    pdf0 = await client.get(f"{u}/students/{k0}/report-card.pdf", headers=s.owner)
    assert b"outside the best five" in pdf0.content

    # best of five counts only for the classes the school lists
    await _settings(client, s, best_of_five_grades=["10", "12"], grace_max_marks=10)
    again = await results()
    assert again[k0]["result"] == "supplementary"
    assert again[k2]["result"] == "pass"  # 7 marks is within 10


async def test_report_card_attendance_uses_the_schools_rules_up_to_the_last_day(
    client: AsyncClient,
) -> None:
    s = await exam_school(client, 1)
    await switch_on(s.setup.org_id, s.setup.jaipur, "attendance")
    kid = s.kids[0]["id"]
    d4, d3, d0 = last_weekday(back=4), last_weekday(back=3), last_weekday(back=0)
    for d, m in ((d4, "P"), (d3, "L"), (d0, "P")):
        r = await mark(client, s.owner, s.sec, d, {kid: m})
        assert r.status_code == 200, r.text
    r = await client.put(
        "/api/v1/platform/settings",
        headers=s.owner,
        json={
            "module": "attendance",
            "key": "late_counts_present",
            "value": False,
            "school_id": str(s.setup.jaipur),
        },
    )
    assert r.status_code == 200, r.text
    ends = last_weekday(back=2)
    p = (
        await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s, ends_on=str(ends)))
    ).json()
    await _marks(client, s, p, {subj: [70] for subj in s.subjects})
    u = f"{X}/plans/{p['id']}"
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).status_code == 200
    pdf = await client.get(f"{u}/students/{kid}/report-card.pdf", headers=s.owner)
    # two school days to the last day, the late one at half a day
    line = next(x for x in pdf.content.split(b"\n") if b"Attendance" in x)
    assert b"Attendance: 1.5 of 2 days" in line, line
