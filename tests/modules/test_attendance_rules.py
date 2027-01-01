"""Staff leave around off days, punch pairing and clocks, partial punch batches, the
dashboard in period-wise schools and the days a pupil is short."""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from httpx import AsyncClient
from sqlalchemy import update

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.attendance.models import AttendanceDevice
from app.modules.attendance.summary import Tally
from tests.access_helpers import make_member
from tests.attendance_helpers import T, att_school, last_weekday, mark, today_ist
from tests.fees_helpers import staff
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import P

IST = ZoneInfo("Asia/Kolkata")
IC = f"{T}/iclock"
CAL = "/api/v1/academic/calendar"


async def _profile(client: AsyncClient, owner, setup):  # type: ignore[no-untyped-def]
    acct = await make_member(setup, "subject_teacher", "sections")
    r = await client.post(
        f"{P}/staff",
        headers=owner,
        json={
            "account_id": str(acct),
            "designation": "PRT",
            "main_school_id": str(setup.jaipur),
            "joined_on": "2024-07-01",
        },
    )
    assert r.status_code == 201, r.text
    return acct, r.json()


async def _device(client: AsyncClient, owner, setup, serial: str, days_back: int = 30) -> str:  # type: ignore[no-untyped-def]
    """A machine added `days_back` days ago; returns its key path."""
    r = await client.post(
        f"{T}/devices",
        headers=owner,
        json={"school_id": str(setup.jaipur), "serial": serial, "name": "Gate"},
    )
    assert r.status_code == 201, r.text
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(
            update(AttendanceDevice)
            .where(AttendanceDevice.serial == serial)
            .values(created_at=datetime.now(UTC) - timedelta(days=days_back))
        )
    return f"{IC}/k/{r.json()['key']}"


async def _day(client: AsyncClient, hr, setup, on: date, staff_id: str):  # type: ignore[no-untyped-def]
    r = await client.get(
        f"{T}/staff/day", headers=hr, params={"school_id": str(setup.jaipur), "on": str(on)}
    )
    assert r.status_code == 200, r.text
    return next(x for x in r.json()["items"] if x["staff_id"] == staff_id)


def _hm(at: str | None) -> str | None:
    return datetime.fromisoformat(at).astimezone(IST).strftime("%H:%M") if at else None


async def test_staff_leave_skips_off_days_and_keeps_presence(client: AsyncClient) -> None:
    setup, owner, year, _, _, _, _ = await att_school(client, pupils=1)
    acct, prof = await _profile(client, owner, setup)
    me = bearer(await token_for(setup.org_id, acct))
    hr = await staff(setup, "hr")
    today = today_ist()
    monday = today - timedelta(days=today.weekday() + 7)
    sunday = monday + timedelta(days=6)
    holiday = monday + timedelta(days=3)
    r = await client.post(
        f"{CAL}/entries",
        headers=owner,
        json={
            "year_id": year["id"],
            "kind": "holiday",
            "start_date": str(holiday),
            "title": {"en": "Local holiday"},
        },
    )
    assert r.status_code == 201, r.text
    # HR marked them present on Tuesday before the leave was decided
    tuesday = monday + timedelta(days=1)
    r = await client.put(
        f"{T}/staff/day",
        headers=hr,
        json={"staff_id": prof["id"], "date": str(tuesday), "status": "present"},
    )
    assert r.status_code == 200, r.text
    ask = await client.post(
        "/api/v1/me/attendance/staff-leave",
        headers=me,
        json={"from_date": str(monday), "to_date": str(sunday), "kind": "casual", "reason": "Trip"},
    )
    assert ask.status_code == 201, ask.text
    ok = await client.post(
        f"{T}/staff/leave/{ask.json()['id']}/decide", headers=hr, json={"approve": True}
    )
    body = ok.json()
    assert body["status"] == "approved"
    assert body["clashes"] == [str(tuesday)]
    assert str(sunday) in body["days_off"]
    assert str(holiday) in body["days_off"]
    # Mon, Wed, Fri, Sat are school days here; Tue was present, Thu a holiday, Sun off
    assert body["days_marked"] == 4
    assert (await _day(client, hr, setup, monday, prof["id"]))["status"] == "leave"
    tue = await _day(client, hr, setup, tuesday, prof["id"])
    assert tue["status"] == "present"
    assert "leave_clash" in tue["flags"]
    assert (await _day(client, hr, setup, sunday, prof["id"]))["status"] == "unmarked"
    assert (await _day(client, hr, setup, holiday, prof["id"]))["status"] == "unmarked"


async def test_punch_pairing_late_clock_and_late_matching(client: AsyncClient) -> None:
    setup, owner, _, _, _, _, _ = await att_school(client, pupils=1)
    school = str(setup.jaipur)
    _a, one = await _profile(client, owner, setup)
    _b, two = await _profile(client, owner, setup)
    kc = await _device(client, owner, setup, "PAIR0001")
    await client.put(
        f"{T}/device-users",
        headers=owner,
        json={"school_id": school, "pin": "1", "staff_id": one["id"]},
    )
    d1, d2 = last_weekday(back=2), last_weekday(back=1)
    future = (datetime.now(IST) + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
    long_ago = (datetime.now(IST) - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S")
    lines = "\n".join(
        [
            f"1\t{d1} 08:55:10\t0\t1",
            f"1\t{d1} 08:55:50\t0\t1",  # a double tap: one punch, so no out
            f"1\t{d2} 09:25:00\t0\t1",
            f"1\t{d2} 09:26:30\t1\t1",  # still the same tap
            f"1\t{d2} 16:00:00\t1\t1",
            f"1\t{future}\t0\t1",  # the machine's clock is days ahead
            f"1\t{long_ago}\t0\t1",  # before the machine was added
            f"2\t{d2} 08:40:00\t0\t1",  # no one matched to this id yet
            f"2\t{d2} 17:10:00\t1\t1",
        ]
    )
    r = await client.post(
        f"{kc}/cdata", params={"SN": "PAIR0001", "table": "ATTLOG", "Stamp": "5"}, content=lines
    )
    assert r.text == "OK: 9"
    hr = await staff(setup, "hr")
    first = await _day(client, hr, setup, d1, one["id"])
    assert (_hm(first["first_in"]), first["last_out"]) == ("08:55", None)
    assert first["flags"] == ["missing_out"]
    assert first["punches"] == 1
    second = await _day(client, hr, setup, d2, one["id"])
    assert (_hm(second["first_in"]), _hm(second["last_out"])) == ("09:25", "16:00")
    assert second["status"] == "present"
    assert second["flags"] == ["late"]
    assert second["late_minutes"] == 25
    devices = (await client.get(f"{T}/devices", headers=owner, params={"school_id": school})).json()
    assert devices["items"][0]["clock_flagged"] == 2

    # the school allows half an hour's grace: 09:25 is no longer late
    s = await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={
            "module": "attendance",
            "key": "staff_late_grace_minutes",
            "value": 30,
            "school_id": school,
        },
    )
    assert s.status_code == 200, s.text
    assert (await _day(client, hr, setup, d2, one["id"]))["flags"] == []

    # id 2 is matched now: the punches it sent earlier make that person's day
    assert (await _day(client, hr, setup, d2, two["id"]))["status"] == "unmarked"
    m = await client.put(
        f"{T}/device-users",
        headers=owner,
        json={"school_id": school, "pin": "2", "staff_id": two["id"]},
    )
    assert m.json()["days_redone"] == 1
    late_match = await _day(client, hr, setup, d2, two["id"])
    assert (_hm(late_match["first_in"]), _hm(late_match["last_out"])) == ("08:40", "17:10")
    # and moving id 2 to someone else takes the day away from them again
    await client.put(
        f"{T}/device-users",
        headers=owner,
        json={"school_id": school, "pin": "2", "staff_id": one["id"]},
    )
    assert (await _day(client, hr, setup, d2, two["id"]))["status"] == "unmarked"


async def test_a_large_batch_is_acknowledged_only_as_far_as_it_was_read(
    client: AsyncClient,
) -> None:
    setup, owner, _, _, _, _, _ = await att_school(client, pupils=1)
    kc = await _device(client, owner, setup, "BATCH0001")
    start = datetime.combine(last_weekday(back=3), datetime.min.time())
    lines = [
        f"900\t{(start + timedelta(seconds=n)).strftime('%Y-%m-%d %H:%M:%S')}\t0\t1"
        for n in range(2100)
    ]
    q = {"SN": "BATCH0001", "table": "ATTLOG", "Stamp": "2100"}
    r = await client.post(f"{kc}/cdata", params=q, content="\n".join(lines))
    assert r.text == "OK: 2000"
    # the stamp stays where it was, so the machine sends the batch again
    hello = await client.get(f"{kc}/cdata", params={"SN": "BATCH0001"})
    assert "ATTLOGStamp=0" in hello.text
    again = await client.post(f"{kc}/cdata", params=q, content="\n".join(lines))
    assert again.text == "OK: 2100"
    hello = await client.get(f"{kc}/cdata", params={"SN": "BATCH0001"})
    assert "ATTLOGStamp=2100" in hello.text
    seen = (
        await client.get(
            f"{T}/device-users", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["unmatched"]
    assert next(u for u in seen if u["pin"] == "900")["punches"] == 2100

    # a body past 512 KB is read up to its last whole line
    wide = [ln + "\t" + "0" * 400 for ln in lines[:1500]]
    size = len(wide[0]) + 1
    big = await client.post(f"{kc}/cdata", params={**q, "Stamp": "9999"}, content="\n".join(wide))
    assert big.text == f"OK: {512 * 1024 // size}"
    hello = await client.get(f"{kc}/cdata", params={"SN": "BATCH0001"})
    assert "ATTLOGStamp=2100" in hello.text


async def test_dashboard_counts_the_first_period_in_period_wise_schools(
    client: AsyncClient,
) -> None:
    setup, owner, year, _, sec, kids, th = await att_school(client, pupils=2)
    school = str(setup.jaipur)
    for key, value in (("mode", "period"), ("periods_per_day", 4)):
        s = await client.put(
            "/api/v1/platform/settings",
            headers=owner,
            json={"module": "attendance", "key": key, "value": value, "school_id": school},
        )
        assert s.status_code == 200, s.text
    d = last_weekday()
    for p, marks in ((1, {kids[0]["id"]: "A"}), (2, {})):
        r = await mark(client, th, sec, d, marks, period=p)
        assert r.status_code == 200, r.text
    got = (
        await client.get(
            f"{T}/reports/daily",
            headers=owner,
            params={"year_id": year["id"], "start": str(d), "end": str(d)},
        )
    ).json()["items"]
    assert len(got) == 1
    # one register per section and day: period 1, where one of two was absent
    assert (got[0]["sections_taken"], got[0]["marked"], got[0]["absent"]) == (1, 2, 1)


def test_days_short_counts_the_days_still_to_come() -> None:
    assert Tally(teaching_days=100, present=60.0).days_short(75) == 60
    assert Tally(teaching_days=4, present=0.5).days_short(75) == 10
    assert Tally(teaching_days=20, present=15.0).days_short(75) == 0
    assert Tally(teaching_days=10, present=8.5).days_short(100) == 2
    t = Tally(teaching_days=100, present=60.0)
    need = t.days_short(75)
    assert (t.present + need) / (t.teaching_days + need) >= 0.75
    assert (t.present + need - 1) / (t.teaching_days + need - 1) < 0.75


__all__ = ["uuid"]
