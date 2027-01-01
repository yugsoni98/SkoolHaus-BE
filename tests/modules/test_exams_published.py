"""Published results stay as families saw them until someone unpublishes; an exempt
subject doesn't hold up a class; nobody who entered or submitted marks approves them."""

import csv
import io

from httpx import AsyncClient

from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.modules.test_b9_end_to_end import _parent

TH = {0: [72, 72, 72], 1: [64, 60, 10], 2: [55, 50, 10], 3: [70, 20, 30], 4: [76, 40, 40]}
IA = {0: [18, 18, 4], 1: [20, 15, 4], 2: [19, 15, 4], 3: [17, 5, 10], 4: [20, 12, 12]}


async def _approved(client: AsyncClient, s, th=TH, ia=IA):  # type: ignore[no-untyped-def]
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    sheets = []
    for i, subj in enumerate(s.subjects):
        sheets.append(await fill(client, s.owner, s, comp["TH"], subj, th[i]))
        sheets.append(await fill(client, s.owner, s, comp["IA"], subj, ia[i]))
    for sh in sheets:
        r = await client.post(f"{X}/sheets/{sh['id']}/approve", headers=s.class_teacher)
        assert r.status_code == 200, r.text
    return p, sheets


async def test_published_results_change_only_after_unpublishing(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    p, sheets = await _approved(client, s)
    u = f"{X}/plans/{p['id']}"
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).status_code == 200
    assert (await client.post(f"{u}/publish", headers=s.owner)).json() == {"published": 3}
    parent = await _parent(client, s, s.kids[0])
    seen = (await client.get("/api/v1/me/results", headers=parent)).json()["children"][0]
    assert [x["result"] for x in seen["results"]] == ["pass"]

    # no one works the results out again or reopens marks while families see them
    again = await client.post(f"{u}/compute", headers=s.owner, json={})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "exams.published"
    assert "unpublish" in again.json()["error"]["message"]
    for who in (s.owner, s.class_teacher):
        r = await client.post(
            f"{X}/sheets/{sheets[0]['id']}/reopen", headers=who, json={"reason": "Recheck"}
        )
        assert r.json()["error"]["code"] == "exams.published"
    res = (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
    assert "incomplete" not in {x["result"] for x in res}

    # unpublishing needs the publish permission and a reason, and is recorded
    assert (
        await client.post(f"{u}/unpublish", headers=s.class_teacher, json={"reason": "Recheck"})
    ).status_code == 403
    assert (await client.post(f"{u}/unpublish", headers=s.owner, json={})).status_code == 422
    r = await client.post(f"{u}/unpublish", headers=s.owner, json={"reason": "Maths recheck"})
    assert r.json() == {"unpublished": 3}
    twice = await client.post(f"{u}/unpublish", headers=s.owner, json={"reason": "Again"})
    assert twice.json()["error"]["code"] == "exams.not_published"
    seen = (await client.get("/api/v1/me/results", headers=parent)).json()["children"][0]
    assert seen["results"] == []
    assert (await client.get(f"{X}/plans/{p['id']}", headers=s.owner)).json()["published"] is False
    ev = await client.get(
        "/api/v1/audit/events",
        headers=s.owner,
        params={"target_type": "assessment_plan", "target_id": p["id"]},
    )
    row = next(e for e in ev.json()["items"] if e["action"] == "exams.results.unpublished")
    assert row["changes"]["reason"] == "Maths recheck"

    # now marks can be fixed, worked out and published again
    r = await client.post(
        f"{X}/sheets/{sheets[0]['id']}/reopen", headers=s.class_teacher, json={"reason": "Fix"}
    )
    assert r.json()["status"] == "open"
    blocked = await client.post(f"{u}/compute", headers=s.owner, json={})
    assert blocked.json()["counts"] == {"incomplete": 3}
    r = await client.post(f"{X}/sheets/{sheets[0]['id']}/submit", headers=s.owner)
    assert r.status_code == 200, r.text
    assert (
        await client.post(f"{X}/sheets/{sheets[0]['id']}/approve", headers=s.class_teacher)
    ).status_code == 200
    await client.post(f"{u}/compute", headers=s.owner, json={})
    assert (await client.post(f"{u}/publish", headers=s.owner)).json() == {"published": 3}
    seen = (await client.get("/api/v1/me/results", headers=parent)).json()["children"][0]
    assert [x["result"] for x in seen["results"]] == ["pass"]


async def test_an_exempt_subject_does_not_hold_up_the_class(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    th = {**TH, 4: [76, "EX", 40]}
    ia = {**IA, 4: [20, "EX", 12]}
    p, _ = await _approved(client, s, th, ia)
    u = f"{X}/plans/{p['id']}"
    counts = (await client.post(f"{u}/compute", headers=s.owner, json={})).json()["counts"]
    assert "incomplete" not in counts
    res = {
        x["student_id"]: x
        for x in (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
    }
    k1 = res[s.kids[1]["id"]]
    ex = [x for x in k1["subjects"] if x.get("exempt")]
    assert len(ex) == 1
    assert (ex[0]["percent"], ex[0]["grade"], ex[0]["missing"]) == (None, None, [])
    # (90 + 75 + 65 + 25) / 4: the exempt subject is left out of the average
    assert (k1["percent"], k1["result"]) == ("63.75", "supplementary")
    assert (await client.post(f"{u}/publish", headers=s.owner)).json() == {"published": 3}
    out = await client.get(f"{u}/export", headers=s.owner, params={"board": "cbse"})
    rows = list(csv.reader(io.StringIO(out.text.lstrip("\ufeff"))))
    assert "Exempt" in {r[-2] for r in rows[1:]}
    pdf = await client.get(f"{u}/students/{s.kids[1]['id']}/report-card.pdf", headers=s.owner)
    assert pdf.content.startswith(b"%PDF")
    # an exempt subject can't be sat as a supplementary exam
    sup = (await client.get(f"{u}/supplementary", headers=s.owner)).json()["items"]
    assert sup[0]["failed"] == [x["subject"] for x in k1["subjects"] if x["passed"] is False]


async def test_whoever_entered_or_submitted_marks_does_not_approve(client: AsyncClient) -> None:
    s = await exam_school(client, 2)
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    # the office enters the marks, the subject teacher submits them
    sheet = await fill(client, s.owner, s, comp["TH"], s.subjects[0], [50, 60], submit=False)
    r = await client.post(f"{X}/sheets/{sheet['id']}/submit", headers=s.teacher)
    assert r.json()["status"] == "submitted"
    own = await client.post(f"{X}/sheets/{sheet['id']}/approve", headers=s.owner)
    assert own.status_code == 403
    assert own.json()["error"]["code"] == "exams.self_approve"
    ok = await client.post(f"{X}/sheets/{sheet['id']}/approve", headers=s.class_teacher)
    assert ok.json()["status"] == "approved"

    # someone who only changed one mark in between can't approve either
    other = await fill(client, s.teacher, s, comp["IA"], s.subjects[0], [10, 12], submit=False)
    ids = [x["student_id"] for x in other["students"]]
    r = await client.put(
        f"{X}/sheets/{other['id']}/marks",
        headers=s.owner,
        json={"marks": [{"student_id": ids[0], "marks": 11}]},
    )
    assert r.status_code == 200
    r = await client.put(
        f"{X}/sheets/{other['id']}/marks",
        headers=s.teacher,
        json={"marks": [{"student_id": ids[0], "marks": 11}]},
    )
    await client.post(f"{X}/sheets/{other['id']}/submit", headers=s.teacher)
    assert (await client.post(f"{X}/sheets/{other['id']}/approve", headers=s.owner)).json()[
        "error"
    ]["code"] == "exams.self_approve"
