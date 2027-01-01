"""Attendance keeps its history: a section move is dated, leave decisions reach every
register and phone, later holidays and voided registers leave the summaries."""

import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.events.models import OutboxEvent
from app.modules.attendance.models import AttendanceMark
from tests.attendance_helpers import T, att_school, last_weekday, mark
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def _events(org_id: uuid.UUID, name: str) -> list[dict]:  # type: ignore[type-arg]
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        rows = (
            await db.execute(
                select(OutboxEvent)
                .where(OutboxEvent.org_id == org_id, OutboxEvent.name == name)
                .order_by(OutboxEvent.id)
            )
        ).scalars()
        return [r.payload for r in rows]


async def _sheet(client: AsyncClient, h, sec, day):  # type: ignore[no-untyped-def]
    r = await client.get(f"{T}/sections/{sec}/sheet", headers=h, params={"on": str(day)})
    assert r.status_code == 200, r.text
    return r.json()


def _ids(sheet) -> list[str]:  # type: ignore[no-untyped-def]
    return [s["student_id"] for s in sheet["students"]]


async def test_a_section_move_keeps_the_old_registers(client: AsyncClient) -> None:
    _setup, owner, _year, secs, sec, kids, _th = await att_school(client, pupils=3)
    other = secs["Class 6 B"]["id"]
    before, moved_on = last_weekday(back=2), last_weekday()
    r = await mark(client, owner, sec, before, {kids[0]["id"]: "A"})
    assert r.status_code == 200, r.text
    enr = kids[0]["enrolment"]["id"]
    r = await client.patch(
        f"{P}/enrolments/{enr}",
        headers=owner,
        json={"section_id": other, "move_on": str(moved_on)},
    )
    assert r.status_code == 200, r.text
    # the old register still has the pupil and their mark
    old = await _sheet(client, owner, sec, before)
    assert kids[0]["id"] in _ids(old)
    # saving the old register again, as the screen sends it, keeps their mark
    r = await mark(
        client,
        owner,
        sec,
        before,
        {kids[0]["id"]: "A", kids[1]["id"]: "L"},
        version=old["version"],
    )
    assert r.status_code == 200, r.text
    old = await _sheet(client, owner, sec, before)
    k0 = next(s for s in old["students"] if s["student_id"] == kids[0]["id"])
    assert k0["mark"] == "A"
    # the new section has them only from the move date; the old one no longer does
    assert kids[0]["id"] not in _ids(await _sheet(client, owner, other, before))
    assert kids[0]["id"] in _ids(await _sheet(client, owner, other, moved_on))
    assert kids[0]["id"] not in _ids(await _sheet(client, owner, sec, moved_on))
    s0 = (await client.get(f"{T}/students/{kids[0]['id']}/summary", headers=owner)).json()
    assert (s0["teaching_days"], s0["absent_days"]) == (1, 1)
    # a move can't be dated before an earlier one
    back = await client.patch(
        f"{P}/enrolments/{enr}",
        headers=owner,
        json={"section_id": sec, "move_on": str(before)},
    )
    assert back.json()["error"]["code"] == "people.move_date"
    # a pupil moved as of that very day is off its roster, yet their mark stays on record
    r = await client.patch(
        f"{P}/enrolments/{kids[1]['enrolment']['id']}",
        headers=owner,
        json={"section_id": other, "move_on": str(before)},
    )
    assert r.status_code == 200, r.text
    old = await _sheet(client, owner, sec, before)
    assert kids[1]["id"] not in _ids(old)
    r = await mark(client, owner, sec, before, {kids[0]["id"]: "A"}, version=old["version"])
    assert r.status_code == 200, r.text
    async with unit_of_work() as db:
        await apply_tenant(db, _setup.org_id)
        kept = (
            await db.execute(
                select(AttendanceMark.mark).where(
                    AttendanceMark.student_id == uuid.UUID(kids[1]["id"])
                )
            )
        ).scalars()
        assert list(kept) == ["L"]


async def _parent(client: AsyncClient, owner, setup, kid):  # type: ignore[no-untyped-def]
    g = (
        await client.post(
            f"{P}/students/{kid['id']}/guardians",
            headers=owner,
            json={
                "relation": "mother",
                "guardian": {
                    "first_name": "Sita",
                    "last_name": "Verma",
                    "phones": [random_phone()],
                },
            },
        )
    ).json()["items"][0]
    inv = await client.post(f"{P}/guardians/{g['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def _ask(client: AsyncClient, parent, kid, day):  # type: ignore[no-untyped-def]
    r = await client.post(
        "/api/v1/me/attendance/leave",
        headers=parent,
        json={
            "student_id": kid["id"],
            "from_date": str(day),
            "to_date": str(day),
            "kind": "medical",
            "reason": "Fever",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_a_leave_decision_reaches_every_register(client: AsyncClient) -> None:
    setup, owner, _year, _secs, sec, kids, th = await att_school(client, pupils=3)
    day = last_weekday()
    assert (await mark(client, th, sec, day, {kids[0]["id"]: "A"})).json()["version"] == 1
    read_before = await _sheet(client, th, sec, day)
    cursor = (await client.get(f"{T}/sync", headers=th)).json()["cursor"]
    parent = await _parent(client, owner, setup, kids[0])
    lv = await _ask(client, parent, kids[0], day)
    ok = await client.post(f"{T}/leave/{lv['id']}/decide", headers=th, json={"approve": True})
    assert ok.json()["status"] == "approved"
    # a save read before the approval is refused rather than putting the pupil back absent
    stale = await mark(client, th, sec, day, {kids[0]["id"]: "A"}, version=read_before["version"])
    assert stale.json()["error"]["code"] == "attendance.stale"
    # a phone that synced before sees the register changed
    pulled = (await client.get(f"{T}/sync", headers=th, params={"since": cursor})).json()
    reg = next(x for x in pulled["registers"] if x["date"] == str(day))
    assert (reg["version"], reg["marks"][kids[0]["id"]]) == (2, "LV")
    # even an explicit absent on a day of approved leave stays leave, with no new message
    fresh = await _sheet(client, th, sec, day)
    r = await mark(client, th, sec, day, {kids[0]["id"]: "A"}, version=fresh["version"])
    assert r.json()["counts"]["LV"] == 1
    absent = [e for e in await _events(setup.org_id, "student.absent")]
    assert len(absent) == 1
    # a rejection also gives the register a new version
    lv2 = await _ask(client, parent, kids[0], last_weekday(back=1))
    await mark(client, owner, sec, last_weekday(back=1), {})
    v = (await _sheet(client, th, sec, last_weekday(back=1)))["version"]
    no = await client.post(f"{T}/leave/{lv2['id']}/decide", headers=th, json={"approve": False})
    assert no.json()["status"] == "rejected"
    assert (await _sheet(client, th, sec, last_weekday(back=1)))["version"] == v + 1


async def test_later_holidays_and_voided_registers_leave_the_summary(
    client: AsyncClient,
) -> None:
    setup, owner, year, _secs, sec, kids, th = await att_school(client, pupils=2)
    days = [last_weekday(back=n) for n in range(3)]
    for d in days:
        r = await mark(client, owner, sec, d, {kids[0]["id"]: "A"})
        assert r.status_code == 200, r.text
    s0 = (await client.get(f"{T}/students/{kids[0]['id']}/summary", headers=owner)).json()
    assert s0["teaching_days"] == 3
    # the office declares one of those days a holiday afterwards
    r = await client.post(
        "/api/v1/academic/calendar/entries",
        headers=owner,
        json={
            "year_id": year["id"],
            "kind": "holiday",
            "start_date": str(days[1]),
            "end_date": str(days[1]),
            "title": {"en": "Rain holiday"},
        },
    )
    assert r.status_code == 201, r.text
    s0 = (await client.get(f"{T}/students/{kids[0]['id']}/summary", headers=owner)).json()
    assert (s0["teaching_days"], s0["absent_days"]) == (2, 2)
    daily = await client.get(
        f"{T}/reports/daily",
        headers=owner,
        params={"year_id": year["id"], "start": str(days[2]), "end": str(days[0])},
    )
    assert str(days[1]) not in {x["date"] for x in daily.json()["items"]}

    # voiding a register: the office only, with a reason, recorded
    body = {"date": str(days[0]), "reason": "Taken for the wrong class"}
    assert (
        await client.post(f"{T}/sections/{sec}/sheet/void", headers=th, json=body)
    ).status_code == 403
    no_reason = await client.post(
        f"{T}/sections/{sec}/sheet/void", headers=owner, json={"date": str(days[0])}
    )
    assert no_reason.status_code == 422
    r = await client.post(f"{T}/sections/{sec}/sheet/void", headers=owner, json=body)
    assert r.status_code == 200, r.text
    assert (r.json()["voided"], r.json()["editable"]) == (True, False)
    s0 = (await client.get(f"{T}/students/{kids[0]['id']}/summary", headers=owner)).json()
    assert (s0["teaching_days"], s0["absent_days"]) == (1, 1)
    again = await mark(client, owner, sec, days[0], {}, version=r.json()["version"])
    assert again.json()["error"]["code"] == "attendance.voided"
    twice = await client.post(f"{T}/sections/{sec}/sheet/void", headers=owner, json=body)
    assert twice.json()["error"]["code"] == "attendance.voided"
    withdrawn = await _events(setup.org_id, "student.absence_withdrawn")
    assert {"student_id": kids[0]["id"], "date": str(days[0])} in withdrawn
    ev = await client.get(
        "/api/v1/audit/events",
        headers=owner,
        params={"target_type": "section", "target_id": sec},
    )
    row = next(e for e in ev.json()["items"] if e["action"] == "attendance.register.voided")
    assert row["changes"]["reason"] == "Taken for the wrong class"
