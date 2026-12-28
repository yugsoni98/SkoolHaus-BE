import uuid

from httpx import AsyncClient

from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.people_helpers import P


async def _plan(client: AsyncClient, s, **kw):  # type: ignore[no-untyped-def]
    r = await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s, **kw))
    assert r.status_code == 201, r.text
    p = r.json()
    return p, {c["code"]: c["id"] for c in p["components"]}


async def test_plan_rules_and_default_scale(client: AsyncClient) -> None:
    s = await exam_school(client, 1)
    bad = plan_body(s)
    bad["components"][1]["weight"] = 10
    r = await client.post(f"{X}/plans", headers=s.owner, json=bad)
    assert r.json()["error"]["code"] == "exams.weights"
    p, _ = await _plan(client, s)
    assert (p["pass_percent"], p["supplementary_max"]) == ("33.00", 1)
    scales = (await client.get(f"{X}/scales", headers=s.owner)).json()["items"]
    cbse = next(x for x in scales if x["name"] == "CBSE nine-point")
    assert p["scale_id"] == cbse["id"]
    assert [b["grade"] for b in cbse["bands"]][:3] == ["A1", "A2", "B1"]
    dup = await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))
    assert dup.json()["error"]["code"] == "exams.plan_exists"
    gap = await client.post(
        f"{X}/scales",
        headers=s.owner,
        json={
            "school_id": str(s.setup.jaipur),
            "name": "Gappy",
            "bands": [{"grade": "P", "from": 0, "to": 40}, {"grade": "Q", "from": 42, "to": 100}],
        },
    )
    assert gap.json()["error"]["code"] == "exams.bands"
    five = await client.post(
        f"{X}/scales",
        headers=s.owner,
        json={
            "school_id": str(s.setup.jaipur),
            "name": "Five point",
            "bands": [{"grade": "A", "from": 80, "to": 100}, {"grade": "B", "from": 0, "to": 79}],
        },
    )
    assert five.status_code == 201, five.text
    best = await client.post(
        f"{X}/plans",
        headers=s.owner,
        json=plan_body(
            s,
            name="Term with tests",
            scale_id=five.json()["id"],
            components=[
                {"code": "PT1", "name": "PT 1", "kind": "internal", "max_marks": 40, "weight": 0},
                {"code": "PT2", "name": "PT 2", "kind": "internal", "max_marks": 40, "weight": 0},
                {"code": "PT3", "name": "PT 3", "kind": "internal", "max_marks": 40, "weight": 0},
                {
                    "code": "TH",
                    "name": "Half yearly",
                    "kind": "theory",
                    "max_marks": 80,
                    "weight": 90,
                },
            ],
            best_of=[{"of": ["PT1", "PT2", "PT3"], "count": 2, "weight": 10}],
        ),
    )
    assert best.status_code == 201, best.text
    # a teacher sees plans but can't make them
    assert (
        await client.get(f"{X}/plans", headers=s.teacher, params={"year_id": s.year["id"]})
    ).status_code == 200
    no = await client.post(f"{X}/plans", headers=s.teacher, json=plan_body(s, name="x"))
    assert no.status_code == 403


async def test_marks_grid_entry_submit_approve_reopen(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    _p, comp = await _plan(client, s)
    mine, other = s.subjects[0], s.subjects[1]
    q = {"component_id": comp["TH"], "section_id": s.sec}
    # the subject teacher opens their own subject only
    no = await client.get(f"{X}/sheets", headers=s.teacher, params={**q, "subject_id": other})
    assert no.status_code == 404
    sheet = (
        await client.get(f"{X}/sheets", headers=s.teacher, params={**q, "subject_id": mine})
    ).json()
    assert sheet["status"] == "open"
    assert len(sheet["students"]) == 3
    ids = [x["student_id"] for x in sheet["students"]]
    u = f"{X}/sheets/{sheet['id']}"
    over = await client.put(
        f"{u}/marks", headers=s.teacher, json={"marks": [{"student_id": ids[0], "marks": 81}]}
    )
    assert over.json()["error"]["code"] == "exams.marks_range"
    both = await client.put(
        f"{u}/marks",
        headers=s.teacher,
        json={"marks": [{"student_id": ids[0], "marks": 5, "absent": True}]},
    )
    assert both.json()["error"]["code"] == "exams.marks_and_absent"
    stranger = await client.put(
        f"{u}/marks",
        headers=s.teacher,
        json={"marks": [{"student_id": str(uuid.uuid4()), "marks": 5}]},
    )
    assert stranger.json()["error"]["code"] == "exams.not_in_section"
    await client.put(
        f"{u}/marks", headers=s.teacher, json={"marks": [{"student_id": ids[0], "marks": 70}]}
    )
    early = await client.post(f"{u}/submit", headers=s.teacher)
    assert early.json()["error"]["code"] == "exams.sheet_incomplete"
    assert early.json()["error"]["details"]["missing"] == 2
    r = await client.put(
        f"{u}/marks",
        headers=s.teacher,
        json={
            "marks": [{"student_id": ids[1], "marks": 40}, {"student_id": ids[2], "absent": True}]
        },
    )
    assert [x["marks"] for x in r.json()["students"]] == ["70.00", "40.00", None]
    assert (await client.post(f"{u}/submit", headers=s.teacher)).json()["status"] == "submitted"
    locked = await client.put(
        f"{u}/marks", headers=s.teacher, json={"marks": [{"student_id": ids[0], "marks": 1}]}
    )
    assert locked.json()["error"]["code"] == "exams.sheet_closed"
    assert (await client.post(f"{u}/approve", headers=s.teacher)).status_code == 403
    ok = await client.post(f"{u}/approve", headers=s.class_teacher)
    assert ok.json()["status"] == "approved"
    again = await client.post(f"{u}/reopen", headers=s.class_teacher, json={"reason": "Typo"})
    assert again.json()["status"] == "open"
    ev = await client.get(
        "/api/v1/audit/events",
        headers=s.owner,
        params={"target_type": "mark_sheet", "target_id": sheet["id"]},
    )
    acts = [e["action"] for e in ev.json()["items"]]
    assert set(acts) >= {"exams.sheet.approved", "exams.sheet.reopened"}


async def test_nobody_approves_their_own_marks(client: AsyncClient) -> None:
    s = await exam_school(client, 1)
    _p, comp = await _plan(client, s)
    sheet = await fill(client, s.owner, s, comp["IA"], s.subjects[2], [15])
    r = await client.post(f"{X}/sheets/{sheet['id']}/approve", headers=s.owner)
    assert r.json()["error"]["code"] == "exams.self_approve"
    assert (
        await client.post(f"{X}/sheets/{sheet['id']}/approve", headers=s.class_teacher)
    ).status_code == 200


async def test_elective_sheets_hold_only_the_pupils_who_chose_it(client: AsyncClient) -> None:
    s = await exam_school(client, 2)
    line = next(ln for ln in s.plan_lines if ln["requirement"] == "elective")
    r = await client.put(
        f"{P}/enrolments/{s.kids[0]['enrolment']['id']}/electives",
        headers=s.owner,
        json={"class_subject_ids": [line["id"]]},
    )
    assert r.status_code == 200, r.text
    _p, comp = await _plan(client, s)
    sheet = (
        await client.get(
            f"{X}/sheets",
            headers=s.owner,
            params={
                "component_id": comp["TH"],
                "section_id": s.sec,
                "subject_id": line["subject_id"],
            },
        )
    ).json()
    assert [x["student_id"] for x in sheet["students"]] == [s.kids[0]["id"]]
