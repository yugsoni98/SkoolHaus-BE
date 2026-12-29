"""Phase 4: attendance setup, period mode, the month register, device users and rooms."""

import io

from httpx import AsyncClient
from openpyxl import load_workbook

from tests.attendance_helpers import T, att_school, last_weekday, mark

TT = "/api/v1/timetable"


def _read(body: bytes) -> list[list[object]]:
    ws = load_workbook(io.BytesIO(body)).worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


async def test_setup_and_the_month_register_in_both_modes(client: AsyncClient) -> None:
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=2)
    school = str(setup.jaipur)
    got = (await client.get(f"{T}/setup", headers=th, params={"school_id": school})).json()
    assert got["mode"] == "daily"
    assert got["periods_per_day"] == 8
    day = last_weekday()
    r = await mark(client, th, sec, day, {kids[1]["id"]: "A"})
    assert r.status_code == 200, r.text
    month = day.strftime("%Y-%m")
    reg = await client.get(f"{T}/sections/{sec}/register", headers=th, params={"month": month})
    rows = _read(reg.content)
    assert rows[0][:3] == ["Roll no.", "Admission no.", "Student"]
    assert rows[0][3] == str(day.day)
    marks = sorted(r[3] for r in rows[1:])
    assert marks == ["A", "P"]
    assert {r[-1] for r in rows[1:]} == {0, 100}
    bad = await client.get(f"{T}/sections/{sec}/register", headers=th, params={"month": "2026-13"})
    assert bad.json()["error"]["code"] == "attendance.month"
    csv = await client.get(
        f"{T}/sections/{sec}/register", headers=th, params={"month": month, "format": "csv"}
    )
    assert csv.content.decode("utf-8-sig").startswith("Roll no.,Admission no.,Student")

    # switch the school to period attendance
    for key, value in (("mode", "period"), ("periods_per_day", 4)):
        s = await client.put(
            "/api/v1/platform/settings",
            headers=owner,
            json={"module": "attendance", "key": key, "value": value, "school_id": school},
        )
        assert s.status_code == 200, s.text
    got = (await client.get(f"{T}/setup", headers=th, params={"school_id": school})).json()
    assert (got["mode"], got["periods_per_day"]) == ("period", 4)
    other = last_weekday(back=1)
    for p in (1, 2):
        r = await mark(client, th, sec, other, {kids[0]["id"]: "A"} if p == 2 else {}, period=p)
        assert r.status_code == 200, r.text
    reg = _read(
        (
            await client.get(
                f"{T}/sections/{sec}/register",
                headers=th,
                params={"month": other.strftime("%Y-%m")},
            )
        ).content
    )
    col = reg[0].index(str(other.day))
    assert sorted(r[col] for r in reg[1:]) == ["1/2", "2/2"]


async def test_device_users_list_unmatched_pins_and_devices_switch_off(
    client: AsyncClient,
) -> None:
    setup, owner, _, _, _, kids, th = await att_school(client, pupils=1)
    school = str(setup.jaipur)
    dev = (
        await client.post(
            f"{T}/devices",
            headers=owner,
            json={"school_id": school, "serial": "CQZ7232460999", "name": "Gate"},
        )
    ).json()
    await client.put(
        f"{T}/device-users",
        headers=owner,
        json={"school_id": school, "pin": "5001", "student_id": kids[0]["id"]},
    )
    day = last_weekday()
    await client.post(
        f"{T}/iclock/cdata",
        params={"SN": "CQZ7232460999", "table": "ATTLOG"},
        content="\n".join(
            [
                f"5001\t{day} 07:50:00\t0\t15",
                f"777\t{day} 07:51:00\t0\t1",
                f"777\t{day} 07:55:00\t0\t1",
            ]
        ),
    )
    users = (
        await client.get(f"{T}/device-users", headers=owner, params={"school_id": school})
    ).json()
    assert [(u["pin"], u["name"]) for u in users["items"]] == [("5001", "Kid00 Verma")]
    assert [(u["pin"], u["punches"]) for u in users["unmatched"]] == [("777", 2)]
    assert (
        await client.get(f"{T}/device-users", headers=th, params={"school_id": school})
    ).status_code == 403
    off = (
        await client.patch(
            f"{T}/devices/{dev['id']}", headers=owner, json={"active": False, "name": "Old gate"}
        )
    ).json()
    assert (off["active"], off["name"]) == (False, "Old gate")
    badip = await client.patch(
        f"{T}/devices/{dev['id']}", headers=owner, json={"allowed_ip": "x.y"}
    )
    assert badip.json()["error"]["code"] == "attendance.ip"
    uid = users["items"][0]["id"]
    assert (await client.delete(f"{T}/device-users/{uid}", headers=owner)).status_code == 204
    after = (
        await client.get(f"{T}/device-users", headers=owner, params={"school_id": school})
    ).json()
    assert after["items"] == []
    assert {u["pin"] for u in after["unmatched"]} == {"5001", "777"}


async def test_rooms_edit_and_go_out_of_use(client: AsyncClient) -> None:
    setup, owner, *_ = await att_school(client, pupils=1)
    r = await client.put(
        f"/api/v1/platform/schools/{setup.jaipur}/modules/timetable",
        headers=owner,
        json={"enabled": True},
    )
    assert r.status_code == 200, r.text
    room = (
        await client.post(
            f"{TT}/rooms",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "code": "LAB1",
                "name": "Physics lab",
                "kind": "lab",
            },
        )
    ).json()
    e = (
        await client.patch(
            f"{TT}/rooms/{room['id']}",
            headers=owner,
            json={"capacity": 30, "name": "Physics Lab A"},
        )
    ).json()
    assert (e["capacity"], e["name"], e["active"]) == (30, "Physics Lab A", True)
    off = (
        await client.patch(f"{TT}/rooms/{room['id']}", headers=owner, json={"active": False})
    ).json()
    assert off["active"] is False
    listed = (
        await client.get(f"{TT}/rooms", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()
    assert listed["items"][0]["active"] is False
