import csv
import io
import uuid
from datetime import timedelta

from httpx import AsyncClient

from tests.attendance_helpers import T, att_school, last_weekday, mark, today_ist
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def _parent(client: AsyncClient, owner, setup, kid):  # type: ignore[no-untyped-def]
    g = (
        await client.post(
            f"{P}/students/{kid['id']}/guardians",
            headers=owner,
            json={
                "relation": "father",
                "guardian": {"first_name": "Raj", "last_name": "Verma", "phones": [random_phone()]},
            },
        )
    ).json()["items"][0]
    inv = await client.post(f"{P}/guardians/{g['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def test_parent_asks_leave_and_the_teacher_approves(client: AsyncClient) -> None:
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=3)
    parent = await _parent(client, owner, setup, kids[0])
    day = last_weekday()
    await mark(client, th, sec, day, {kids[0]["id"]: "A"})
    r = await client.post(
        "/api/v1/me/attendance/leave",
        headers=parent,
        json={
            "student_id": kids[0]["id"],
            "from_date": str(day),
            "to_date": str(day),
            "kind": "medical",
            "reason": "Fever",
        },
    )
    assert r.status_code == 201, r.text
    lv = r.json()
    assert lv["status"] == "pending"
    other = await client.post(
        "/api/v1/me/attendance/leave",
        headers=parent,
        json={
            "student_id": kids[1]["id"],
            "from_date": str(day),
            "to_date": str(day),
            "kind": "medical",
            "reason": "Fever",
        },
    )
    assert other.status_code == 404
    dup = await client.post(
        "/api/v1/me/attendance/leave",
        headers=parent,
        json={
            "student_id": kids[0]["id"],
            "from_date": str(day),
            "to_date": str(day),
            "kind": "family",
            "reason": "Wedding",
        },
    )
    assert dup.json()["error"]["code"] == "attendance.leave_overlap"
    pending = (await client.get(f"{T}/leave", headers=th, params={"section_id": sec})).json()
    assert [x["id"] for x in pending["items"]] == [lv["id"]]
    ok = await client.post(
        f"{T}/leave/{lv['id']}/decide", headers=th, json={"approve": True, "note": "Get well soon"}
    )
    assert ok.json()["status"] == "approved"
    sheet = (
        await client.get(f"{T}/sections/{sec}/sheet", headers=th, params={"on": str(day)})
    ).json()
    first = next(s for s in sheet["students"] if s["student_id"] == kids[0]["id"])
    assert (first["mark"], first["on_leave"]) == ("LV", True)
    again = await client.post(f"{T}/leave/{lv['id']}/decide", headers=th, json={"approve": False})
    assert again.json()["error"]["code"] == "attendance.leave_decided"
    # the office's own letter needs someone else to decide it
    letter = (
        await client.post(
            f"{T}/leave",
            headers=th,
            json={
                "student_id": kids[2]["id"],
                "from_date": str(today_ist() + timedelta(days=7)),
                "to_date": str(today_ist() + timedelta(days=8)),
                "kind": "sports",
                "reason": "District meet",
            },
        )
    ).json()
    self_ok = await client.post(
        f"{T}/leave/{letter['id']}/decide", headers=th, json={"approve": True}
    )
    assert self_ok.json()["error"]["code"] == "attendance.self_approve"
    mine = (await client.get("/api/v1/me/attendance", headers=parent)).json()["items"]
    assert [m["student_id"] for m in mine] == [kids[0]["id"]]
    assert mine[0]["summary"]["leave_days"] == 1
    assert mine[0]["leave"][0]["status"] == "approved"


async def test_summary_and_the_shortage_report(client: AsyncClient) -> None:
    _setup, owner, year, _, sec, kids, th = await att_school(client, pupils=2)
    # four days back by the owner (past the teacher's window); kid 0 misses three
    days = [last_weekday(back=n) for n in range(4)]
    for n, d in enumerate(days):
        marks = {kids[0]["id"]: "A"} if n < 3 else {kids[0]["id"]: "H"}
        marks[kids[1]["id"]] = "L"
        r = await mark(client, owner, sec, d, marks)
        assert r.status_code == 200, r.text
    s0 = (await client.get(f"{T}/students/{kids[0]['id']}/summary", headers=th)).json()
    assert (s0["teaching_days"], s0["present_days"], s0["absent_days"]) == (4, 0.5, 3)
    assert s0["percent"] == 12.5
    assert s0["below_minimum"] is True
    # 10.5 of 14 days reaches 75%: each day attended adds a teaching day too
    assert s0["days_short"] == 10
    s1 = (await client.get(f"{T}/students/{kids[1]['id']}/summary", headers=th)).json()
    assert (s1["percent"], s1["late"]) == (100.0, 4)
    rep = await client.get(f"{T}/reports/shortage", headers=th, params={"year_id": year["id"]})
    rows = list(csv.reader(io.StringIO(rep.content.decode("utf-8-sig"))))
    assert len(rows) == 2
    assert rows[1][0].startswith("Kid00")
    filled = await client.post(f"{T}/years/{year['id']}/udise-days", headers=owner)
    assert filled.json()["students"] == 2
    e = (await client.get(f"{P}/students/{kids[1]['id']}", headers=owner)).json()["enrolment"]
    assert e is not None
