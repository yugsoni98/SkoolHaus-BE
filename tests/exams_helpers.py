from types import SimpleNamespace
from typing import Any

from httpx import AsyncClient

from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import A, add_student, school_year

X = "/api/v1/exams"


async def exam_school(client: AsyncClient, pupils: int = 3) -> SimpleNamespace:
    """Jaipur with exams on, Class 6 A with `pupils` students, a subject teacher for the
    first marked subject and a class teacher."""
    setup, owner, year, secs = await school_year(client)
    r = await client.put(
        f"/api/v1/platform/schools/{setup.jaipur}/modules/exams",
        headers=owner,
        json={"enabled": True},
    )
    assert r.status_code == 200, r.text
    owner = {**owner, "X-School-Id": str(setup.jaipur)}
    sec = secs["Class 6 A"]
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    cls = next(c for c in tree["classes"] if c["id"] == sec["class_id"])
    plan = (await client.get(f"{A}/classes/{cls['id']}/plan", headers=owner)).json()
    lines = [
        ln
        for ln in plan["lines"]
        if ln["requirement"] == "compulsory" and ln.get("assessed", "marks") == "marks"
    ]
    kids = [
        await add_student(
            client,
            owner,
            setup.jaipur,
            sec["id"],
            f"Kid{n:02d}",
            "Verma",
            enrolment={"section_id": sec["id"], "joined_on": year["start_date"]},
        )
        for n in range(pupils)
    ]
    subj = await make_member(setup, "subject_teacher", "sections")
    r = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": sec["id"],
            "account_id": str(subj),
            "subject_id": lines[0]["subject_id"],
            "kind": "subject_teacher",
            "valid_from": year["start_date"],
        },
    )
    assert r.status_code == 201, r.text
    ct = await make_member(setup, "class_teacher", "sections")
    r = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={"section_id": sec["id"], "account_id": str(ct), "kind": "class_teacher"},
    )
    assert r.status_code == 201, r.text
    return SimpleNamespace(
        setup=setup,
        owner=owner,
        year=year,
        secs=secs,
        sec=sec["id"],
        cls=cls["id"],
        plan_lines=plan["lines"],
        subjects=[ln["subject_id"] for ln in lines],
        kids=kids,
        teacher=bearer(await token_for(setup.org_id, subj), setup.jaipur),
        class_teacher=bearer(await token_for(setup.org_id, ct), setup.jaipur),
    )


def plan_body(s: SimpleNamespace, **kw: Any) -> dict[str, Any]:
    return {
        "year_id": s.year["id"],
        "class_id": s.cls,
        "name": "Annual 2026-27",
        "components": [
            {"code": "TH", "name": "Annual exam", "kind": "theory", "max_marks": 80, "weight": 80},
            {
                "code": "IA",
                "name": "Internal assessment",
                "kind": "internal",
                "max_marks": 20,
                "weight": 20,
            },
        ],
        **kw,
    }


async def fill(
    client: AsyncClient,
    h: dict[str, str],
    s: SimpleNamespace,
    comp: str,
    subject: str,
    marks: list[Any],
    submit: bool = True,
) -> dict[str, Any]:
    sheet = (
        await client.get(
            f"{X}/sheets",
            headers=h,
            params={"component_id": comp, "section_id": s.sec, "subject_id": subject},
        )
    ).json()
    rows = []
    for st, m in zip(sheet["students"], marks, strict=True):
        rows.append(
            {
                "student_id": st["student_id"],
                **(
                    {"absent": True}
                    if m == "AB"
                    else {"exempt": True}
                    if m == "EX"
                    else {"marks": m}
                ),
            }
        )
    r = await client.put(f"{X}/sheets/{sheet['id']}/marks", headers=h, json={"marks": rows})
    assert r.status_code == 200, r.text
    if submit:
        r = await client.post(f"{X}/sheets/{sheet['id']}/submit", headers=h)
        assert r.status_code == 200, r.text
    return sheet
