"""Publishing checks for clashes, substitutes are checked and can be cancelled, and a bell
schedule can have a half day."""

import uuid
from datetime import date, timedelta

from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core.db.ids import uuid7
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.attendance.models import LeaveRequest
from app.modules.timetable.models import TimetableSlot
from tests.academic_helpers import make_year
from tests.access_helpers import make_member, switch_on
from tests.attendance_helpers import today_ist
from tests.modules.test_timetable import BELLS, TT, tt_school
from tests.people_helpers import A, P

HALF = [
    {"n": 1, "start": "08:00", "end": "08:40"},
    {"n": 2, "start": "08:40", "end": "09:20"},
    {"break": "Recess", "start": "09:20", "end": "09:35"},
    {"n": 3, "start": "09:35", "end": "10:15"},
    {"n": 4, "start": "10:15", "end": "10:55"},
]


def _next_monday() -> date:
    today = today_ist()
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7)


async def _new_tt(client: AsyncClient, owner, year, name: str = "Term 1", **kw):  # type: ignore[no-untyped-def]
    r = await client.post(
        f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": name, **kw}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _slots(client: AsyncClient, owner, tt_id: str) -> list[dict]:  # type: ignore[type-arg,no-untyped-def]
    return (await client.get(f"{TT}/timetables/{tt_id}", headers=owner)).json()["slots"]


async def test_publishing_refuses_a_timetable_with_clashes(client: AsyncClient) -> None:
    setup, owner, year, secs, teachers, subjects = await tt_school(client)
    tt = await _new_tt(client, owner, year)
    await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    slots = await _slots(client, owner, tt["id"])
    a6, b6 = secs["Class 6 A"]["id"], secs["Class 6 B"]["id"]
    mine = next(s for s in slots if s["section_id"] == a6 and s["teacher_id"])
    then = {
        s["subject_id"]
        for s in slots
        if s["section_id"] == b6 and (s["day"], s["period"]) == (mine["day"], mine["period"])
    }
    other = next(s for s in subjects if s not in then)
    # a row the screens can't make, as a race or an old copy might leave it
    extra = uuid7()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        db.add(
            TimetableSlot(
                id=extra,
                org_id=setup.org_id,
                school_id=setup.jaipur,
                timetable_id=uuid.UUID(tt["id"]),
                section_id=uuid.UUID(b6),
                day=mine["day"],
                period=mine["period"],
                subject_id=uuid.UUID(other),
            )
        )
    listed = (await client.get(f"{TT}/timetables/{tt['id']}/clashes", headers=owner)).json()
    kinds = {c["kind"] for c in listed["clashes"]}
    assert kinds == {"section_busy"}
    busy = listed["clashes"][0]
    assert (busy["day"], busy["period"], busy["day_name"]) == (
        mine["day"],
        mine["period"],
        ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][mine["day"]],
    )
    assert {x["section_id"] for x in busy["lessons"]} == {b6}
    assert len(busy["lessons"]) == 2
    pub = await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)
    assert pub.status_code == 409
    assert pub.json()["error"]["code"] == "timetable.clashes"
    assert pub.json()["error"]["details"]["clashes"]
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(delete(TimetableSlot).where(TimetableSlot.id == extra))
    assert (await client.get(f"{TT}/timetables/{tt['id']}/clashes", headers=owner)).json()[
        "clashes"
    ] == []
    ok = await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)
    assert ok.json()["status"] == "published", ok.text
    assert teachers


async def test_a_teacher_booked_in_another_school_is_a_clash(client: AsyncClient) -> None:
    setup, owner, year, secs, teachers, subjects = await tt_school(client)
    t0 = teachers[subjects[0]]
    a6 = secs["Class 6 A"]["id"]
    # Ajmer, the same organisation, teaches t0 on Mondays in period 1
    aj = {**owner, "X-School-Id": str(setup.ajmer)}
    y2 = await make_year(
        client,
        aj,
        setup.ajmer,
        start=date.fromisoformat(year["start_date"]),
        end_date=year["end_date"],
        board="state",
        early_start_reason="Test year that includes today",
    )
    await client.post(f"{A}/years/{y2['id']}/activate", headers=aj)
    await client.post(f"{A}/subjects/preset", headers=aj, json={"school_id": str(setup.ajmer)})
    await client.post(
        f"{A}/classes/preset",
        headers=aj,
        json={"year_id": y2["id"], "from_grade": "6", "to_grade": "6", "sections": 1},
    )
    tree = (await client.get(f"{A}/structure", headers=aj, params={"year_id": y2["id"]})).json()
    cls = tree["classes"][0]
    await client.post(f"{A}/classes/{cls['id']}/plan/preset", headers=aj)
    plan = (await client.get(f"{A}/classes/{cls['id']}/plan", headers=aj)).json()
    await switch_on(setup.org_id, setup.ajmer, "timetable")
    b = await client.post(
        f"{TT}/bell-schedules",
        headers=aj,
        json={"year_id": y2["id"], "name": "Day", "periods": BELLS},
    )
    assert b.status_code == 201, b.text
    ajtt = await _new_tt(client, aj, y2)
    r = await client.put(
        f"{TT}/timetables/{ajtt['id']}/slots",
        headers=aj,
        json={
            "section_id": cls["sections"][0]["id"],
            "day": 0,
            "period": 1,
            "subject_id": plan["lines"][0]["subject_id"],
            "teacher_id": t0,
        },
    )
    assert r.status_code == 200, r.text
    assert (await client.post(f"{TT}/timetables/{ajtt['id']}/publish", headers=aj)).json()[
        "status"
    ] == "published"

    # Jaipur puts t0 in Monday period 1 too: publishing is refused
    tt = await _new_tt(client, owner, year)
    r = await client.put(
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={"section_id": a6, "day": 0, "period": 1, "subject_id": subjects[0], "teacher_id": t0},
    )
    assert r.status_code == 200, r.text
    pub = await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)
    assert pub.json()["error"]["code"] == "timetable.clashes"
    clash = pub.json()["error"]["details"]["clashes"][0]
    assert clash["kind"] == "teacher_other_school"
    assert clash["other_time"] == "08:00-08:40"
    assert clash["other_school"]

    # the solver leaves t0 free then, so a generated timetable publishes
    await client.request(
        "DELETE",
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={"section_id": a6, "day": 0, "period": 1, "subject_id": subjects[0]},
    )
    await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    slots = await _slots(client, owner, tt["id"])
    assert slots
    assert not [s for s in slots if s["teacher_id"] == t0 and (s["day"], s["period"]) == (0, 1)]
    ok = await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)
    assert ok.json()["status"] == "published", ok.text


async def test_substitutes_are_checked_and_cover_can_be_cancelled(client: AsyncClient) -> None:
    setup, owner, year, _secs, teachers, subjects = await tt_school(client)
    tt = await _new_tt(client, owner, year)
    await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    assert (await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)).json()[
        "status"
    ] == "published"
    t0 = teachers[subjects[0]]
    monday = _next_monday()

    async def suggest(on: date) -> list[dict]:  # type: ignore[type-arg]
        r = await client.get(
            f"{TT}/substitutions/suggest",
            headers=owner,
            params={"year_id": year["id"], "on": str(on), "teacher_id": t0},
        )
        assert r.status_code == 200, r.text
        return r.json()["periods"]

    async def cover(on: date, slot: str, who: str):  # type: ignore[no-untyped-def]
        return await client.post(
            f"{TT}/substitutions",
            headers=owner,
            json={"date": str(on), "slot_id": slot, "substitute_id": who},
        )

    sug = await suggest(monday)
    p = next(x for x in sug if len(x["candidates"]) >= 2)
    away, fine = p["candidates"][0]["teacher_id"], p["candidates"][1]["teacher_id"]
    # `away` has leave approved for that Monday
    prof = await client.post(
        f"{P}/staff",
        headers=owner,
        json={
            "account_id": away,
            "designation": "TGT",
            "main_school_id": str(setup.jaipur),
            "joined_on": "2024-07-01",
        },
    )
    assert prof.status_code == 201, prof.text
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        db.add(
            LeaveRequest(
                id=uuid7(),
                org_id=setup.org_id,
                school_id=setup.jaipur,
                staff_id=uuid.UUID(prof.json()["id"]),
                from_date=monday,
                to_date=monday,
                kind="casual",
                reason="Wedding",
                status="approved",
            )
        )
    r = await cover(monday, p["slot_id"], away)
    assert r.json()["error"]["code"] == "timetable.substitute_away"
    again = next(x for x in await suggest(monday) if x["slot_id"] == p["slot_id"])
    assert away not in {c["teacher_id"] for c in again["candidates"]}

    # someone who doesn't work at this school can't cover
    stranger = await make_member(setup, "subject_teacher", "sections")
    r = await cover(monday, p["slot_id"], str(stranger))
    assert r.json()["error"]["code"] == "timetable.substitute_not_here"

    # a Monday the calendar closes gets no cover
    shut = monday + timedelta(days=7)
    r = await client.post(
        "/api/v1/academic/calendar/entries",
        headers=owner,
        json={
            "year_id": year["id"],
            "kind": "holiday",
            "start_date": str(shut),
            "title": {"en": "Fair"},
        },
    )
    assert r.status_code == 201, r.text
    assert await suggest(shut) == []
    r = await cover(shut, p["slot_id"], fine)
    assert r.json()["error"]["code"] == "timetable.not_school_day"

    # good cover, then cancelled
    made = await cover(monday, p["slot_id"], fine)
    assert made.status_code == 201, made.text
    gone = await client.post(
        f"{TT}/substitutions/{made.json()['id']}/cancel",
        headers=owner,
        json={"reason": "Back early"},
    )
    assert gone.json()["cancelled"] is True
    listed = (
        await client.get(
            f"{TT}/substitutions",
            headers=owner,
            params={"school_id": str(setup.jaipur), "on": str(monday)},
        )
    ).json()["items"]
    assert listed == []
    log = (
        await client.get(
            "/api/v1/audit/events",
            headers=owner,
            params={"action": "timetable.substitution.cancelled"},
        )
    ).json()["items"]
    assert len(log) == 1

    # cover on a past day is on record and stays
    last_monday = monday - timedelta(days=7)
    if last_monday >= date.fromisoformat(year["start_date"]):
        old = await cover(last_monday, p["slot_id"], fine)
        assert old.status_code == 201, old.text
        kept = await client.post(
            f"{TT}/substitutions/{old.json()['id']}/cancel", headers=owner, json={}
        )
        assert kept.json()["error"]["code"] == "timetable.sub_past"


async def test_a_half_day_runs_on_its_own_periods(client: AsyncClient) -> None:
    _setup, owner, year, secs, _teachers, subjects = await tt_school(client)
    a6 = secs["Class 6 A"]["id"]
    bells = (
        await client.get(f"{TT}/bell-schedules", headers=owner, params={"year_id": year["id"]})
    ).json()["items"][0]
    bad = await client.patch(
        f"{TT}/bell-schedules/{bells['id']}",
        headers=owner,
        json={"half_days": [6], "half_day_periods": HALF},
    )
    assert bad.json()["error"]["code"] == "timetable.half_day"
    extra = [*HALF, {"n": 12, "start": "11:00", "end": "11:40"}]
    bad = await client.patch(
        f"{TT}/bell-schedules/{bells['id']}",
        headers=owner,
        json={"half_days": [5], "half_day_periods": extra},
    )
    assert bad.json()["error"]["code"] == "timetable.half_day"

    # a published timetable teaching Saturday period 7 stops a half day that cuts it
    tt = await _new_tt(client, owner, year)
    r = await client.put(
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={"section_id": a6, "day": 5, "period": 7, "subject_id": subjects[0]},
    )
    assert r.status_code == 200, r.text
    assert (await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)).json()[
        "status"
    ] == "published"
    cut = await client.patch(
        f"{TT}/bell-schedules/{bells['id']}",
        headers=owner,
        json={"half_days": [5], "half_day_periods": HALF},
    )
    assert cut.json()["error"]["code"] == "timetable.half_day_cuts"
    assert cut.json()["error"]["details"]["periods"] == [{"day": 5, "period": 7}]

    # a new schedule with a Saturday half day: the solver and the views keep to it
    nb = await client.post(
        f"{TT}/bell-schedules",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": "Winter",
            "periods": BELLS,
            "half_days": [5],
            "half_day_periods": HALF,
        },
    )
    assert nb.status_code == 201, nb.text
    assert (nb.json()["half_days"], len(nb.json()["half_day_periods"])) == ([5], 5)
    t2 = await _new_tt(client, owner, year, name="Winter", bell_schedule_id=nb.json()["id"])
    no = await client.put(
        f"{TT}/timetables/{t2['id']}/slots",
        headers=owner,
        json={"section_id": a6, "day": 5, "period": 6, "subject_id": subjects[0]},
    )
    assert no.json()["error"]["code"] == "timetable.no_such_period"
    gen = await client.post(f"{TT}/timetables/{t2['id']}/generate", headers=owner)
    assert gen.status_code == 200, gen.text
    grid = (await client.get(f"{TT}/timetables/{t2['id']}", headers=owner)).json()
    assert grid["half_days"] == [5]
    saturday = [s for s in grid["slots"] if s["day"] == 5]
    assert saturday
    assert max(s["period"] for s in saturday) <= 4
    assert (await client.get(f"{TT}/timetables/{t2['id']}/clashes", headers=owner)).json()[
        "clashes"
    ] == []

    # renaming keeps the half day as sent
    ren = await client.patch(
        f"{TT}/bell-schedules/{nb.json()['id']}",
        headers=owner,
        json={"name": "Winter 2", "half_days": [5], "half_day_periods": HALF},
    )
    assert (ren.json()["name"], ren.json()["half_days"]) == ("Winter 2", [5])


__all__ = ["select"]
