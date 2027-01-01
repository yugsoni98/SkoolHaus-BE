"""Audit coverage: the safety net for writes and downloads, the routes that now record what
they do, and updates that keep old and new values (sensitive ones only as fingerprints)."""

import json
import uuid
from typing import Any

import httpx
from fastapi import Response
from sqlalchemy import text

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.http.deps import TenantDB
from app.main import create_app
from app.modules.access.actor import CurrentActor
from app.modules.audit.verify import verify_org
from app.modules.audit.writer import audit, diff, fingerprint
from tests.access_helpers import make_member, make_org_setup, switch_on
from tests.attendance_helpers import T, att_school, last_weekday, mark
from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.fees_helpers import F, fee_school
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, add_student, school_year


async def _rows(org_id: uuid.UUID, request_id: str | None = None) -> list[dict[str, Any]]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        sql = "SELECT * FROM audit_event"
        params: dict[str, Any] = {}
        if request_id:
            sql += " WHERE request_id = :r"
            params["r"] = request_id
        res = await db.execute(text(sql + " ORDER BY seq"), params)
        return [dict(r) for r in res.mappings()]


def _rid() -> str:
    return f"test-{uuid.uuid4().hex[:20]}"


async def test_safety_net_records_unaudited_writes_and_downloads_once() -> None:
    app = create_app()
    calls: list[str] = []

    async def plain_write(thing_id: uuid.UUID, actor: CurrentActor) -> dict[str, str]:
        calls.append("plain")
        return {"ok": "yes"}

    async def audited_write(actor: CurrentActor, db: TenantDB) -> dict[str, str]:
        await audit(db, "test.own_audit", target_type="thing", target_id="t1")
        return {"ok": "yes"}

    async def failing_write(actor: CurrentActor) -> Response:
        return Response(status_code=409)

    async def file_download(actor: CurrentActor) -> Response:
        return Response(
            "a,b\n1,2\n",
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="things.csv"'},
        )

    async def open_write() -> dict[str, str]:
        return {"ok": "yes"}

    app.add_api_route("/api/v1/zz-test/things/{thing_id}", plain_write, methods=["POST"])
    app.add_api_route("/api/v1/zz-test/audited", audited_write, methods=["PUT"])
    app.add_api_route("/api/v1/zz-test/failing", failing_write, methods=["DELETE"])
    app.add_api_route("/api/v1/zz-test/export", file_download, methods=["GET"])
    app.add_api_route("/api/v1/zz-test/open", open_write, methods=["POST"])

    setup = await make_org_setup()
    admin_id = await make_member(setup, "school_admin")
    h = bearer(await token_for(setup.org_id, admin_id), setup.jaipur)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        thing = uuid.uuid4()
        r1, r2, r3, r4, r5 = _rid(), _rid(), _rid(), _rid(), _rid()
        assert (
            await c.post(
                f"/api/v1/zz-test/things/{thing}",
                headers={**h, "X-Request-Id": r1},
                params={"note": "x"},
            )
        ).status_code == 200
        assert (
            await c.put("/api/v1/zz-test/audited", headers={**h, "X-Request-Id": r2})
        ).status_code == 200
        assert (
            await c.delete("/api/v1/zz-test/failing", headers={**h, "X-Request-Id": r3})
        ).status_code == 409
        assert (
            await c.get(
                "/api/v1/zz-test/export",
                headers={**h, "X-Request-Id": r4},
                params={"year": "2026", "token": "abc"},
            )
        ).status_code == 200
        assert (
            await c.post("/api/v1/zz-test/open", headers={"X-Request-Id": r5})
        ).status_code == 200

    (row,) = await _rows(setup.org_id, r1)
    assert row["action"] == "api.write"
    assert (row["target_type"], row["target_id"]) == ("thing", str(thing))
    assert row["actor_account_id"] == admin_id
    assert row["school_id"] == setup.jaipur
    assert row["changes"]["route"] == "/api/v1/zz-test/things/{thing_id}"
    assert row["changes"]["method"] == "POST"
    assert row["changes"]["ids"] == {"thing_id": str(thing)}

    own = await _rows(setup.org_id, r2)
    assert [x["action"] for x in own] == ["test.own_audit"]  # no second, generic row
    assert await _rows(setup.org_id, r3) == []  # refused writes changed nothing

    (dl,) = await _rows(setup.org_id, r4)
    assert dl["action"] == "api.download"
    assert dl["changes"]["file"] == "things.csv"
    assert dl["changes"]["query"] == {"year": "2026", "token": "***"}
    # Nobody signed in: nothing to pin a row on, and no organisation to write it to.
    assert calls == ["plain"]
    async with unit_of_work() as db:
        assert (await verify_org(db, setup.org_id)).ok


async def test_marks_attendance_and_timetable_writes_are_audited(
    client: httpx.AsyncClient,
) -> None:
    s = await exam_school(client)
    plan = await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))
    assert plan.status_code == 201, plan.text
    comp = next(c for c in plan.json()["components"] if c["code"] == "TH")
    sheet = await fill(client, s.teacher, s, comp["id"], s.subjects[0], [70, "AB", 55], False)
    rid = _rid()
    again = [
        {"student_id": st["student_id"], "marks": m}
        for st, m in zip(sheet["students"], [72, 10, 55], strict=True)
    ]
    r = await client.put(
        f"{X}/sheets/{sheet['id']}/marks",
        headers={**s.teacher, "X-Request-Id": rid},
        json={"marks": again},
    )
    assert r.status_code == 200, r.text
    (row,) = await _rows(s.setup.org_id, rid)
    assert row["action"] == "exams.marks.saved"
    changed = {c["student_id"]: c for c in row["changes"]["changed"]}
    first = changed[sheet["students"][0]["student_id"]]
    assert (first["from"]["marks"], first["to"]["marks"]) == ("70", "72")
    second = changed[sheet["students"][1]["student_id"]]
    assert second["from"]["absent"] is True
    assert second["to"]["marks"] == "10"
    assert sheet["students"][2]["student_id"] not in changed  # unchanged pupils stay out

    rid = _rid()
    r = await client.post(
        f"{X}/sheets/{sheet['id']}/submit", headers={**s.teacher, "X-Request-Id": rid}
    )
    assert r.status_code == 200, r.text
    assert [x["action"] for x in await _rows(s.setup.org_id, rid)] == ["exams.sheet.submitted"]

    rid = _rid()
    r = await client.get(
        f"{X}/sheets/{sheet['id']}/download",
        headers={**s.teacher, "X-Request-Id": rid},
        params={"format": "csv"},
    )
    assert r.status_code == 200
    (dl,) = await _rows(s.setup.org_id, rid)
    assert dl["action"] == "download.exams.mark_sheet"
    assert (dl["changes"]["format"], dl["changes"]["rows"]) == ("csv", 3)

    # Attendance taken the same day, then corrected within the window.
    setup, owner, _year, _secs, sec, kids, th = await att_school(client, pupils=2)
    day = last_weekday()
    rid = _rid()
    r = await mark(client, {**th, "X-Request-Id": rid}, sec, day, {kids[0]["id"]: "A"})
    assert r.status_code == 200, r.text
    (taken,) = await _rows(setup.org_id, rid)
    assert taken["action"] == "attendance.taken"
    assert taken["changes"]["marks"] == {kids[0]["id"]: "A"}
    rid = _rid()
    r = await mark(client, {**th, "X-Request-Id": rid}, sec, day, {kids[0]["id"]: "P"}, 1)
    assert r.status_code == 200, r.text
    (fixed,) = await _rows(setup.org_id, rid)
    assert fixed["action"] == "attendance.changed"
    assert fixed["changes"]["marks"] == {kids[0]["id"]: ["A", "P"]}

    # Punch machine user ids, matched to a pupil and removed again.
    rid = _rid()
    r = await client.put(
        f"{T}/device-users",
        headers={**owner, "X-Request-Id": rid},
        json={"school_id": str(setup.jaipur), "pin": "1042", "student_id": kids[1]["id"]},
    )
    assert r.status_code == 200, r.text
    (m,) = await _rows(setup.org_id, rid)
    assert m["action"] == "attendance.device_user.matched"
    assert m["changes"]["machine_user_id"] == "1042"
    assert m["changes"]["to"]["student_id"] == kids[1]["id"]

    # Timetable rooms keep what changed.
    await switch_on(setup.org_id, setup.jaipur, "timetable")
    room = await client.post(
        "/api/v1/timetable/rooms",
        headers=owner,
        json={"school_id": str(setup.jaipur), "code": "R1", "name": "Room one"},
    )
    assert room.status_code == 201, room.text
    rid = _rid()
    r = await client.patch(
        f"/api/v1/timetable/rooms/{room.json()['id']}",
        headers={**owner, "X-Request-Id": rid},
        json={"name": "Science lab", "kind": "lab"},
    )
    assert r.status_code == 200, r.text
    (ch,) = await _rows(setup.org_id, rid)
    assert ch["action"] == "timetable.room.changed"
    assert ch["changes"]["name"] == {"from": "Room one", "to": "Science lab"}


async def test_fee_writes_and_downloads_are_audited(client: httpx.AsyncClient) -> None:
    setup, owner, year, _secs, heads, _st = await fee_school(client)
    rid = _rid()
    r = await client.patch(
        f"{F}/heads/{heads['TRN']}",
        headers={**owner, "X-Request-Id": rid},
        json={"name": {"en": "Bus"}},
    )
    assert r.status_code == 200, r.text
    (row,) = await _rows(setup.org_id, rid)
    assert row["action"] == "fees.head.changed"
    assert row["changes"]["name"] == {"from": {"en": "TRN"}, "to": {"en": "Bus"}}

    rid = _rid()
    r = await client.post(
        f"{F}/late-fees/run",
        headers={**owner, "X-Request-Id": rid},
        params={"school_id": str(setup.jaipur)},
    )
    assert r.status_code == 200, r.text
    assert [x["action"] for x in await _rows(setup.org_id, rid)] == ["fees.late_fees.run"]

    rid = _rid()
    r = await client.get(
        f"{F}/reports/defaulters",
        headers={**owner, "X-Request-Id": rid},
        params={"school_id": str(setup.jaipur)},
    )
    assert r.status_code == 200
    (dl,) = await _rows(setup.org_id, rid)
    assert dl["action"] == "download.fees.defaulters"
    assert dl["school_id"] == setup.jaipur
    assert "students" in dl["changes"]["details"]

    # A structure replaced while in draft keeps what changed.
    draft = await client.post(
        f"{F}/structures",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": "Draft",
            "grade_levels": ["2"],
            "lines": [{"head_id": heads["TUI"], "amount": 100_000}],
            "instalments": [{"label": "Year", "due_on": year["end_date"], "percent": 100}],
        },
    )
    assert draft.status_code == 201, draft.text
    rid = _rid()
    r = await client.put(
        f"{F}/structures/{draft.json()['id']}",
        headers={**owner, "X-Request-Id": rid},
        json={
            "year_id": year["id"],
            "name": "Draft two",
            "grade_levels": ["2"],
            "lines": [{"head_id": heads["TUI"], "amount": 150_000}],
            "instalments": [{"label": "Year", "due_on": year["end_date"], "percent": 100}],
        },
    )
    assert r.status_code == 200, r.text
    (upd,) = await _rows(setup.org_id, rid)
    assert upd["changes"]["name"] == {"from": "Draft", "to": "Draft two"}
    assert upd["changes"]["total"] == {"from": 100_000, "to": 150_000}


def test_diff_keeps_values_except_sensitive_ones() -> None:
    out = diff(
        {"first_name": "Ira", "social_category": "obc", "phones": ["+919000000001"]},
        {"first_name": "Irra", "social_category": "sc", "phones": ["+919000000001"]},
    )
    assert out["first_name"] == {"from": "Ira", "to": "Irra"}
    assert out["social_category"]["changed"] is True
    assert out["social_category"]["to_fingerprint"] == fingerprint("sc")
    assert "obc" not in json.dumps(out)
    assert '"sc"' not in json.dumps(out)
    assert "phones" not in out  # unchanged


async def test_student_and_guardian_updates_keep_values_not_secrets(
    client: httpx.AsyncClient,
) -> None:
    setup, owner, _year, secs = await school_year(client)
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Ira", "Jain")
    rid = _rid()
    r = await client.patch(
        f"{P}/students/{kid['id']}",
        headers={**owner, "X-Request-Id": rid},
        json={"first_name": "Irra", "social_category": "obc", "blood_group": "B+"},
    )
    assert r.status_code == 200, r.text
    # The answer shows the sensitive fields back, so their reads are recorded too.
    (row,) = [x for x in await _rows(setup.org_id, rid) if x["action"] == "people.student.updated"]
    assert row["changes"]["first_name"] == {"from": "Ira", "to": "Irra"}
    assert row["changes"]["social_category"]["to_fingerprint"] == fingerprint("obc")
    assert row["changes"]["blood_group"]["changed"] is True
    dumped = json.dumps(row["changes"])
    assert "obc" not in dumped
    assert "B+" not in dumped

    phone, new_phone = random_phone(), random_phone()
    g = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "phones": [phone], "occupation": "Doctor"},
        },
    )
    assert g.status_code == 201, g.text
    gid = g.json()["items"][0]["id"]
    rid = _rid()
    r = await client.patch(
        f"{P}/guardians/{gid}",
        headers={**owner, "X-Request-Id": rid},
        json={"phones": [new_phone], "occupation": "Surgeon", "income_band": "5l_10l"},
    )
    assert r.status_code == 200, r.text
    (row,) = [x for x in await _rows(setup.org_id, rid) if x["action"] == "people.guardian.updated"]
    assert row["changes"]["occupation"] == {"from": "Doctor", "to": "Surgeon"}
    assert row["changes"]["phones"]["changed"] is True
    dumped = json.dumps(row["changes"])
    assert phone[-10:] not in dumped
    assert new_phone[-10:] not in dumped
    assert "5l_10l" not in dumped
