"""B9 from plan to published report card: marks for five subjects, approval, results,
publishing, the parent's view, the report card, the board export and the progress card."""

import csv
import io
import uuid

from httpx import AsyncClient

from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def _parent(client: AsyncClient, s, kid):  # type: ignore[no-untyped-def]
    g = (
        await client.post(
            f"{P}/students/{kid['id']}/guardians",
            headers=s.owner,
            json={
                "relation": "father",
                "guardian": {
                    "first_name": "Ramesh",
                    "last_name": "Verma",
                    "phones": [random_phone()],
                },
            },
        )
    ).json()["items"][0]
    inv = await client.post(f"{P}/guardians/{g['id']}/invite", headers=s.owner)
    return bearer(await token_for(s.setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def test_plan_to_published_report_card(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    # kid 0 does well; kid 1 fails one subject; kid 2 fails two
    th = {0: [72, 72, 72], 1: [64, 60, 10], 2: [55, 50, 10], 3: [70, 20, 30], 4: [76, 40, 40]}
    ia = {0: [18, 18, 4], 1: [20, 15, 4], 2: [19, 15, 4], 3: [17, 5, 10], 4: [20, "AB", 12]}
    sheets = []
    for i, subj in enumerate(s.subjects):
        sheets.append(await fill(client, s.owner, s, comp["TH"], subj, th[i]))
        sheets.append(await fill(client, s.owner, s, comp["IA"], subj, ia[i]))
    u = f"{X}/plans/{p['id']}"
    r = await client.post(f"{u}/compute", headers=s.owner, json={})
    assert r.json()["counts"] == {"incomplete": 3}
    res = (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
    assert len(res[0]["missing"]) == 5  # nothing approved yet
    blocked = await client.post(f"{u}/publish", headers=s.owner)
    assert blocked.json()["error"]["code"] == "exams.incomplete"
    for sh in sheets:
        a = await client.post(f"{X}/sheets/{sh['id']}/approve", headers=s.class_teacher)
        assert a.status_code == 200, a.text
    r = await client.post(f"{u}/compute", headers=s.class_teacher, json={"section_id": s.sec})
    assert r.json()["counts"] == {"pass": 1, "supplementary": 1, "fail": 1}, r.text
    res = {
        x["student_id"]: x
        for x in (await client.get(f"{u}/results", headers=s.owner)).json()["items"]
    }
    k0 = res[s.kids[0]["id"]]
    # (90 + 84 + 74 + 87 + 96) / 5
    assert (k0["percent"], k0["grade"], k0["result"]) == ("86.20", "A2", "pass")
    assert [x["subject"] for x in k0["subjects"]] == ["ENG", "HIN", "MATH", "SCI", "SST"]
    k1 = res[s.kids[1]["id"]]
    assert [x["passed"] for x in k1["subjects"]].count(False) == 1
    absent = next(x for x in k1["subjects"] if x["parts"].get("IA") == "absent")
    # 40 of 80 in theory and absent in internal assessment, which counts as zero
    assert (absent["percent"], absent["grade"], absent["passed"]) == ("40.00", "D", True)
    assert res[s.kids[2]["id"]]["result"] == "fail"
    rem = await client.put(
        f"{u}/students/{s.kids[0]['id']}/remark",
        headers=s.class_teacher,
        json={"remark": "Keeps working hard"},
    )
    assert rem.json()["remark"] == "Keeps working hard"

    parent = await _parent(client, s, s.kids[0])
    before = (await client.get("/api/v1/me/results", headers=parent)).json()
    assert before["children"][0]["results"] == []
    hidden = await client.get(
        f"/api/v1/me/results/{p['id']}/students/{s.kids[0]['id']}/report-card.pdf", headers=parent
    )
    assert hidden.status_code == 404
    # a class teacher can't publish; the office can
    assert (await client.post(f"{u}/publish", headers=s.class_teacher)).status_code == 403
    pub = await client.post(f"{u}/publish", headers=s.owner)
    assert pub.json() == {"published": 3}
    mine = (await client.get("/api/v1/me/results", headers=parent)).json()["children"]
    assert [x["result"] for x in mine[0]["results"]] == ["pass"]
    assert mine[0]["results"][0]["remark"] == "Keeps working hard"
    pdf = await client.get(
        f"/api/v1/me/results/{p['id']}/students/{s.kids[0]['id']}/report-card.pdf", headers=parent
    )
    assert pdf.content.startswith(b"%PDF")
    other = await client.get(
        f"/api/v1/me/results/{p['id']}/students/{s.kids[1]['id']}/report-card.pdf", headers=parent
    )
    assert other.status_code == 404
    staff_pdf = await client.get(
        f"{u}/students/{s.kids[1]['id']}/report-card.pdf", headers=s.class_teacher
    )
    assert staff_pdf.status_code == 200
    assert staff_pdf.headers["content-type"] == "application/pdf"

    # after publishing, nobody reopens marks until the results are unpublished
    late = await client.post(
        f"{X}/sheets/{sheets[0]['id']}/reopen", headers=s.class_teacher, json={"reason": "Recheck"}
    )
    assert late.json()["error"]["code"] == "exams.published"

    out = await client.get(f"{u}/export", headers=s.owner, params={"board": "cbse"})
    rows = list(csv.reader(io.StringIO(out.text.lstrip("\ufeff"))))
    assert rows[0][:5] == ["Board", "Roll no.", "Board reference", "Student", "Subject code"]
    assert rows[0][5:7] == ["TH", "IA"]
    assert len(rows) == 1 + 3 * 5
    assert {r[0] for r in rows[1:]} == {"CBSE"}
    assert (await client.get(f"{u}/export", headers=s.class_teacher)).status_code == 403


async def test_progress_card_from_four_sides(client: AsyncClient) -> None:
    s = await exam_school(client, 1)
    kid = s.kids[0]
    body = {
        "student_id": kid["id"],
        "year_id": s.year["id"],
        "term": 1,
        "goal": "effective_communicator",
        "level": "proficient",
        "note": "Speaks up",
    }
    r = await client.put(f"{X}/hpc", headers=s.class_teacher, json=body)
    assert r.status_code == 200, r.text
    peer = await client.put(
        f"{X}/hpc", headers=s.teacher, json={**body, "source": "peer", "level": "progressing"}
    )
    assert peer.status_code == 200, peer.text
    bad = await client.put(f"{X}/hpc", headers=s.teacher, json={**body, "source": "parent"})
    assert bad.status_code == 422
    parent = await _parent(client, s, kid)
    mine = await client.put(
        "/api/v1/me/hpc",
        headers=parent,
        json={
            "student_id": kid["id"],
            "year_id": s.year["id"],
            "term": 1,
            "goal": "health_wellbeing",
            "level": "advanced",
            "note": "Plays cricket daily",
        },
    )
    assert mine.json()["source"] == "parent", mine.text
    got = (
        await client.get(
            f"{X}/students/{kid['id']}/hpc", headers=s.owner, params={"year_id": s.year["id"]}
        )
    ).json()["items"]
    assert {(x["goal"], x["source"]) for x in got} == {
        ("effective_communicator", "teacher"),
        ("effective_communicator", "peer"),
        ("health_wellbeing", "parent"),
    }
    stranger = await client.put(
        "/api/v1/me/hpc",
        headers=parent,
        json={
            "student_id": str(uuid.uuid4()),
            "year_id": s.year["id"],
            "term": 1,
            "goal": "health_wellbeing",
            "level": "advanced",
        },
    )
    assert stranger.status_code == 404


async def test_student_fills_the_self_part(client: AsyncClient) -> None:
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
    from app.modules.identity.accounts import NewAccount, create_account

    s = await exam_school(client, 1)
    kid = s.kids[0]
    async with unit_of_work() as db:
        await apply_tenant(db, s.setup.org_id)
        with tenant_scope(TenantContext(org_id=s.setup.org_id)):
            acct = await create_account(
                db,
                s.setup.org_id,
                NewAccount(
                    "Kid00", "student", phone=random_phone(), person_id=uuid.UUID(kid["person_id"])
                ),
            )
            acct.status = "active"
            acct_id = acct.id
    me = bearer(await token_for(s.setup.org_id, acct_id))
    r = await client.put(
        "/api/v1/me/hpc",
        headers=me,
        json={
            "student_id": kid["id"],
            "year_id": s.year["id"],
            "term": 2,
            "goal": "involved_learner",
            "level": "progressing",
        },
    )
    assert r.json()["source"] == "self", r.text
