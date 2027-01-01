"""Phase 3: Excel and CSV in and out, editable grade scales, marks sheets as files and
supplementary exams."""

import io
from typing import Any

import pytest
from httpx import AsyncClient
from openpyxl import Workbook, load_workbook

from app.core import sheets
from app.core.http.errors import ValidationFailed
from tests.access_helpers import make_member
from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import P, school_year

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


def _xlsx(rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _read(body: bytes) -> list[list[Any]]:
    ws = load_workbook(io.BytesIO(body)).worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def test_written_cells_never_become_formulas() -> None:
    body = sheets.xlsx_bytes(["name"], [['=HYPERLINK("http://x","y")'], ["Asha"]])
    ws = load_workbook(io.BytesIO(body)).worksheets[0]
    assert ws["A2"].data_type == "s"
    assert ws["A2"].value.startswith("=HYPERLINK")
    csv = sheets.csv_bytes(["name"], [["=1+1"], ["-250"]]).decode("utf-8-sig")
    assert csv.splitlines()[1:] == ["'=1+1", "-250"]
    with pytest.raises(ValidationFailed) as e:
        sheets.read_rows(b"PK\x03\x04not really a zip")
    assert e.value.code == "sheets.unreadable"


async def test_students_come_in_from_excel_and_go_out_in_the_same_columns(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs = await school_year(client)
    tpl = await client.get(f"{P}/import/template", headers=owner)
    assert tpl.headers["content-type"] == XLSX
    head = _read(tpl.content)[0]
    assert head[:6] == ["first_name", "last_name", "birth_date", "gender", "class", "section"]
    body = _xlsx(
        [
            head,
            [
                "Isha",
                "Patel",
                "12-03-2014",
                "F",
                "6",
                "A",
                "XL/1",
                1,
                "OBC",
                "Nikhil Patel",
                "9829011111",
                "",
                "",
            ],
            [None] * len(head),  # a blank row is skipped
            [
                "Om",
                "Patel",
                "2013-07-01",
                "M",
                "6",
                "A",
                "XL/2",
                2,
                "",
                "Nikhil Patel",
                "9829011111",
                "Pooja Patel",
                "9829012222",
            ],
        ]
    )
    q = {"year_id": year["id"]}
    checked = (await client.post(f"{P}/import", headers=owner, params=q, content=body)).json()
    assert (checked["valid_rows"], checked["error_count"]) == (2, 0), checked
    saved = (
        await client.post(
            f"{P}/import", headers=owner, params={**q, "check_only": "false"}, content=body
        )
    ).json()
    assert saved["saved"] == 2

    out = await client.get(f"{P}/exports/students", headers=owner, params=q)
    rows = _read(out.content)
    assert rows[0][:4] == ["admission_number", "first_name", "last_name", "birth_date"]
    isha = next(r for r in rows if r[0] == "XL/1")
    by = dict(zip(rows[0], isha, strict=True))
    assert (by["birth_date"], by["gender"], by["class"], by["section"]) == (
        "12/03/2014",
        "F",
        "6",
        "A",
    )
    assert (by["social_category"], by["father_name"], by["father_phone"]) == (
        "OBC",
        "Nikhil Patel",
        "+919829011111",
    )
    csv = await client.get(f"{P}/exports/students", headers=owner, params={**q, "format": "csv"})
    assert csv.headers["content-type"].startswith("text/csv")
    assert "XL/2" in csv.content.decode("utf-8-sig")

    # a class teacher downloads only their own section, without whole-school export
    ct = await make_member(setup, "class_teacher", "sections")
    r = await client.post(
        "/api/v1/academic/teaching-assignments",
        headers=owner,
        json={
            "section_id": secs["Class 7 B"]["id"],
            "account_id": str(ct),
            "kind": "class_teacher",
        },
    )
    assert r.status_code == 201, r.text
    teacher = bearer(await token_for(setup.org_id, ct), setup.jaipur)
    assert (await client.get(f"{P}/exports/students", headers=teacher, params=q)).status_code == 404
    mine = await client.get(
        f"{P}/exports/students",
        headers=teacher,
        params={**q, "section_id": secs["Class 7 B"]["id"]},
    )
    assert mine.status_code == 200
    assert [r[0] for r in _read(mine.content)[1:]] == []  # nobody in 7 B yet


async def test_scales_edit_until_results_are_published(client: AsyncClient) -> None:
    s = await exam_school(client, 1)
    bands = [{"grade": "A", "from": 60, "to": 100}, {"grade": "B", "from": 0, "to": 59}]
    sc = (
        await client.post(
            f"{X}/scales",
            headers=s.owner,
            json={"school_id": str(s.setup.jaipur), "name": "Two bands", "bands": bands},
        )
    ).json()
    u = f"{X}/scales/{sc['id']}"
    three = [
        {"grade": "A", "from": 75, "to": 100},
        {"grade": "B", "from": 40, "to": 74},
        {"grade": "C", "from": 0, "to": 39},
    ]
    r = await client.patch(u, headers=s.owner, json={"name": "Three bands", "bands": three})
    assert (r.json()["name"], len(r.json()["bands"])) == ("Three bands", 3)
    gap = await client.patch(
        u, headers=s.owner, json={"bands": [{"grade": "A", "from": 50, "to": 100}]}
    )
    assert gap.status_code == 422
    assert (await client.patch(u, headers=s.teacher, json={"name": "x"})).status_code == 403
    spare = (
        await client.post(
            f"{X}/scales",
            headers=s.owner,
            json={"school_id": str(s.setup.jaipur), "name": "Spare", "bands": bands},
        )
    ).json()
    assert (await client.delete(f"{X}/scales/{spare['id']}", headers=s.owner)).status_code == 204

    p = (
        await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s, scale_id=sc["id"]))
    ).json()
    used = await client.delete(u, headers=s.owner)
    assert used.json()["error"]["code"] == "exams.scale_in_use"
    comp = {c["code"]: c["id"] for c in p["components"]}
    sheets_ = []
    for subj in s.subjects:
        sheets_.append(await fill(client, s.owner, s, comp["TH"], subj, [70]))
        sheets_.append(await fill(client, s.owner, s, comp["IA"], subj, [18]))
    for sh in sheets_:
        await client.post(f"{X}/sheets/{sh['id']}/approve", headers=s.class_teacher)
    pu = f"{X}/plans/{p['id']}"
    await client.post(f"{pu}/compute", headers=s.owner, json={})
    assert (await client.post(f"{pu}/publish", headers=s.owner)).json() == {"published": 1}
    locked = await client.patch(u, headers=s.owner, json={"bands": bands})
    assert locked.json()["error"]["code"] == "exams.scale_in_use"
    renamed = await client.patch(u, headers=s.owner, json={"name": "Three bands 2026"})
    assert renamed.status_code == 200


async def test_marks_sheet_goes_out_and_comes_back_as_a_file(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = next(c for c in p["components"] if c["code"] == "TH")
    sheet = (
        await client.get(
            f"{X}/sheets",
            headers=s.teacher,
            params={"component_id": comp["id"], "section_id": s.sec, "subject_id": s.subjects[0]},
        )
    ).json()
    dl = await client.get(f"{X}/sheets/{sheet['id']}/download", headers=s.teacher)
    assert dl.headers["content-type"] == XLSX
    rows = _read(dl.content)
    assert rows[0] == [
        "roll_number",
        "admission_number",
        "name",
        "marks (out of 80)",
        "absent",
        "remark",
    ]
    assert len(rows) == 4
    numbers = [r[1] for r in rows[1:]]
    filled = [
        rows[0],
        [None, numbers[0], None, 72, None, "Good"],
        [None, numbers[1], None, None, "AB", None],
        [None, numbers[2], None, 95, None, None],
        [None, "NOPE/9", None, 10, None, None],
    ]
    up = f"{X}/sheets/{sheet['id']}/upload"
    bad = (await client.post(up, headers=s.teacher, content=_xlsx(filled))).json()
    assert [e["row"] for e in bad["errors"]] == [4, 5]
    assert bad["saved"] == 0
    filled[3][3], filled = 61, filled[:4]
    ok = (
        await client.post(
            up, headers=s.teacher, params={"check_only": "false"}, content=_xlsx(filled)
        )
    ).json()
    assert (ok["rows"], ok["saved"], ok["errors"]) == (3, 3, [])
    after = (
        await client.get(
            f"{X}/sheets",
            headers=s.teacher,
            params={"component_id": comp["id"], "section_id": s.sec, "subject_id": s.subjects[0]},
        )
    ).json()
    got = {st["student_id"]: (st["marks"], st["absent"]) for st in after["students"]}
    assert sorted(got.values(), key=str) == sorted(
        [("72.00", False), (None, True), ("61.00", False)], key=str
    )
    # a CSV works the same way
    csv = "admission_number,marks\n" + f"{numbers[1]},40\n"
    r = (
        await client.post(
            up, headers=s.teacher, params={"check_only": "false"}, content=csv.encode()
        )
    ).json()
    assert r["saved"] == 1
    other = await client.post(up, headers=s.class_teacher, content=csv.encode())
    assert other.status_code in (200, 404)  # the class teacher of this section may enter too


async def test_supplementary_exam_settles_the_result(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    th = {0: [72, 72, 72], 1: [64, 60, 10], 2: [55, 50, 10], 3: [70, 20, 30], 4: [76, 40, 40]}
    ia = {0: [18, 18, 4], 1: [20, 15, 4], 2: [19, 15, 4], 3: [17, 5, 10], 4: [20, 12, 12]}
    sh = []
    for i, subj in enumerate(s.subjects):
        sh.append(await fill(client, s.owner, s, comp["TH"], subj, th[i]))
        sh.append(await fill(client, s.owner, s, comp["IA"], subj, ia[i]))
    for x in sh:
        await client.post(f"{X}/sheets/{x['id']}/approve", headers=s.class_teacher)
    u = f"{X}/plans/{p['id']}"
    counts = (await client.post(f"{u}/compute", headers=s.owner, json={})).json()["counts"]
    assert counts == {"pass": 1, "supplementary": 1, "fail": 1}
    listed = (await client.get(f"{u}/supplementary", headers=s.owner)).json()["items"]
    assert len(listed) == 1
    kid = listed[0]["student_id"]
    failed = listed[0]["failed"]
    assert len(failed) == 1
    k = f"{u}/students/{kid}/supplementary"
    passed_subject = next(
        x["subject"]
        for x in (await client.get(f"{u}/results", headers=s.owner)).json()["items"][0]["subjects"]
        if x["passed"]
    )
    wrong = await client.put(k, headers=s.owner, json={"subject": passed_subject, "marks": 50})
    assert wrong.json()["error"]["code"] in ("exams.not_failed",)
    assert (
        await client.put(k, headers=s.teacher, json={"subject": failed[0], "marks": 50})
    ).status_code == 403
    # a recorded mark waits for a second person before it counts
    first = await client.put(
        k, headers=s.owner, json={"subject": failed[0], "marks": 20, "max_marks": 80}
    )
    assert first.json()["result"] == "supplementary"
    assert first.json()["entry"]["status"] == "entered"
    # the theory paper again, out of 80; the 5 of 20 internal marks stay: 28 + 5 = 33%
    fixed = await client.put(
        k, headers=s.owner, json={"subject": failed[0], "marks": 28, "max_marks": 80}
    )
    assert fixed.json()["result"] == "supplementary"
    ok_url = f"{k}/{failed[0]}/approve"
    own = await client.post(ok_url, headers=s.owner)
    assert own.json()["error"]["code"] == "exams.self_approve"
    good = (await client.post(ok_url, headers=s.class_teacher)).json()
    assert good["result"] == "supp_passed"
    sub = next(x for x in good["subjects"] if x["subject"] == failed[0])
    assert sub["supplementary"] == {"percent": "33.00", "passed": True, "absent": False}
    assert sub["passed"] is False  # the first attempt stays as it was
    late = await client.put(k, headers=s.owner, json={"subject": failed[0], "marks": 10})
    assert late.json()["error"]["code"] == "exams.supp_approved"
    listed = (await client.get(f"{u}/supplementary", headers=s.owner)).json()["items"]
    assert listed[0]["entries"][failed[0]]["marks"] == "28.00"
    assert listed[0]["entries"][failed[0]]["status"] == "approved"
    ev = await client.get(
        "/api/v1/audit/events",
        headers=s.owner,
        params={"target_type": "student", "target_id": kid},
    )
    assert "exams.supplementary.approved" in {e["action"] for e in ev.json()["items"]}
    pdf = await client.get(f"{u}/students/{kid}/report-card.pdf", headers=s.owner)
    assert pdf.content.startswith(b"%PDF")
    xl = await client.get(f"{u}/export", headers=s.owner, params={"format": "xlsx"})
    assert _read(xl.content)[0][0] == "Board"
