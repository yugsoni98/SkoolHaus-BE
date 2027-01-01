from datetime import datetime
from zoneinfo import ZoneInfo

from httpx import AsyncClient

from tests.access_helpers import make_member
from tests.attendance_helpers import T, att_school, last_weekday
from tests.fees_helpers import staff
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import P

IST = ZoneInfo("Asia/Kolkata")
IC = f"{T}/iclock"


async def _added_days_ago(setup, serial: str, days: int = 30) -> None:  # type: ignore[no-untyped-def]
    """Punches dated before a machine was added are not counted, so tests date it back."""
    from datetime import UTC, timedelta

    from sqlalchemy import update

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.attendance.models import AttendanceDevice

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(
            update(AttendanceDevice)
            .where(AttendanceDevice.serial == serial)
            .values(created_at=datetime.now(UTC) - timedelta(days=days))
        )


async def _teacher_profile(client: AsyncClient, owner, setup):  # type: ignore[no-untyped-def]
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


async def test_punch_machine_builds_staff_days(client: AsyncClient) -> None:
    setup, owner, _, _, _, kids, _ = await att_school(client, pupils=1)
    _acct, prof = await _teacher_profile(client, owner, setup)
    dev = await client.post(
        f"{T}/devices",
        headers=owner,
        json={"school_id": str(setup.jaipur), "serial": "CQZ7232460123", "name": "Main gate"},
    )
    assert dev.status_code == 201, dev.text
    key = dev.json()["key"]
    await _added_days_ago(setup, "CQZ7232460123")
    assert dev.json()["push_path"] == f"/iclock/k/{key}/"
    assert dev.json()["has_key"] is True
    KC = f"{IC}/k/{key}"
    dup = await client.post(
        f"{T}/devices",
        headers=owner,
        json={"school_id": str(setup.jaipur), "serial": "CQZ7232460123", "name": "Again"},
    )
    assert dup.json()["error"]["code"] == "attendance.device_taken"
    await client.put(
        f"{T}/device-users",
        headers=owner,
        json={"school_id": str(setup.jaipur), "pin": "101", "staff_id": prof["id"]},
    )
    await client.put(
        f"{T}/device-users",
        headers=owner,
        json={"school_id": str(setup.jaipur), "pin": "5001", "student_id": kids[0]["id"]},
    )

    unknown = await client.get(f"{KC}/cdata", params={"SN": "NOPE123", "options": "all"})
    assert unknown.status_code == 404
    hello = await client.get(f"{KC}/cdata", params={"SN": "CQZ7232460123", "options": "all"})
    assert hello.status_code == 200
    assert hello.text.startswith("GET OPTION FROM: CQZ7232460123\n")
    assert "ATTLOGStamp=0" in hello.text

    day = last_weekday(back=1)
    lines = "\n".join(
        [
            f"101\t{day} 08:55:10\t0\t1\t0\t0\t0",
            f"101\t{day} 16:05:00\t1\t1\t0\t0\t0",
            f"101\t{day} 12:00:00\t1\t1\t0\t0\t0",
            f"5001\t{day} 07:50:00\t0\t15\t0\t0\t0",
            f"999\t{day} 07:51:00\t0\t1",
            "garbage line",
        ]
    )
    r = await client.post(
        f"{KC}/cdata",
        params={"SN": "CQZ7232460123", "table": "ATTLOG", "Stamp": "9999"},
        content=lines,
    )
    # every line read is acknowledged, the unreadable one too, so none is sent again
    assert r.text == "OK: 6"
    again = await client.post(
        f"{KC}/cdata", params={"SN": "CQZ7232460123", "table": "ATTLOG"}, content=lines
    )
    assert again.text == "OK: 6"
    assert (await client.get(f"{KC}/getrequest", params={"SN": "CQZ7232460123"})).text == "OK"
    assert (
        "ATTLOGStamp=9999" in (await client.get(f"{KC}/cdata", params={"SN": "CQZ7232460123"})).text
    )

    hr = await staff(setup, "hr")
    days = (
        await client.get(
            f"{T}/staff/day", headers=hr, params={"school_id": str(setup.jaipur), "on": str(day)}
        )
    ).json()
    me = next(x for x in days["items"] if x["staff_id"] == prof["id"])
    assert me["status"] == "present"
    assert datetime.fromisoformat(me["first_in"]).astimezone(IST).strftime("%H:%M") == "08:55"
    assert datetime.fromisoformat(me["last_out"]).astimezone(IST).strftime("%H:%M") == "16:05"


async def test_staff_leave_and_hr_corrections(client: AsyncClient) -> None:
    setup, owner, _, _, _, _, _ = await att_school(client, pupils=1)
    acct, prof = await _teacher_profile(client, owner, setup)
    me = bearer(await token_for(setup.org_id, acct))
    hr = await staff(setup, "hr")
    day = last_weekday()
    ask = await client.post(
        "/api/v1/me/attendance/staff-leave",
        headers=me,
        json={"from_date": str(day), "to_date": str(day), "kind": "sick", "reason": "Fever"},
    )
    assert ask.status_code == 201, ask.text
    assert (
        await client.post(
            f"{T}/staff/leave/{ask.json()['id']}/decide",
            headers={**me, "X-School-Id": str(setup.jaipur)},
            json={"approve": True},
        )
    ).status_code == 403
    ok = await client.post(
        f"{T}/staff/leave/{ask.json()['id']}/decide", headers=hr, json={"approve": True}
    )
    assert ok.json()["status"] == "approved"
    mine = (await client.get("/api/v1/me/attendance/staff-leave", headers=me)).json()["items"]
    assert [x["status"] for x in mine] == ["approved"]
    assert (await client.get("/api/v1/me/attendance/staff-leave", headers=hr)).json()["items"] == []
    days = (
        await client.get(
            f"{T}/staff/day", headers=hr, params={"school_id": str(setup.jaipur), "on": str(day)}
        )
    ).json()
    assert next(x for x in days["items"] if x["staff_id"] == prof["id"])["status"] == "leave"
    fix = await client.put(
        f"{T}/staff/day",
        headers=hr,
        json={"staff_id": prof["id"], "date": str(day), "status": "on_duty", "note": "Exam duty"},
    )
    assert fix.json()["status"] == "on_duty"
    teacher = await staff(setup, "class_teacher")
    assert (
        await client.get(f"{T}/staff/day", headers=teacher, params={"school_id": str(setup.jaipur)})
    ).status_code == 403


async def test_serial_alone_is_not_enough(client: AsyncClient) -> None:
    """The serial is printed on the machine, so a call needs the machine's key or the pinned
    address. Refused calls are counted on the machine and the first one an hour is audited."""
    setup, owner, _, _, _, _, _ = await att_school(client, pupils=1)
    school = str(setup.jaipur)
    dev = (
        await client.post(
            f"{T}/devices",
            headers=owner,
            json={"school_id": school, "serial": "FORGE0001", "name": "Staff room"},
        )
    ).json()
    line = f"101\t{last_weekday()} 08:55:10\t0\t1"
    forged = await client.post(
        f"{IC}/cdata", params={"SN": "FORGE0001", "table": "ATTLOG"}, content=line
    )
    assert forged.status_code == 404
    wrong = await client.post(
        f"{IC}/k/not-the-key/cdata", params={"SN": "FORGE0001", "table": "ATTLOG"}, content=line
    )
    assert wrong.status_code == 404
    listed = (await client.get(f"{T}/devices", headers=owner, params={"school_id": school})).json()[
        "items"
    ][0]
    assert (listed["refused_count"], listed["refused_ip"]) == (2, "127.0.0.1")
    assert "key" not in listed
    log = (
        await client.get(
            "/api/v1/audit/events", headers=owner, params={"action": "attendance.device.refused"}
        )
    ).json()
    assert len(log["items"]) == 1

    # a new key replaces the old one at once
    fresh = (await client.post(f"{T}/devices/{dev['id']}/key", headers=owner)).json()
    assert fresh["key"] != dev["key"]
    assert fresh["refused_count"] == 0
    old = await client.get(f"{IC}/k/{dev['key']}/cdata", params={"SN": "FORGE0001"})
    assert old.status_code == 404
    ok = await client.get(f"{IC}/k/{fresh['key']}/cdata", params={"SN": "FORGE0001"})
    assert ok.status_code == 200

    # a pinned address lets a machine that can't send a key through
    await client.patch(f"{T}/devices/{dev['id']}", headers=owner, json={"allowed_ip": "127.0.0.1"})
    assert (await client.get(f"{IC}/cdata", params={"SN": "FORGE0001"})).status_code == 200
