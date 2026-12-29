from httpx import AsyncClient

from tests.attendance_helpers import att_school

S = "/api/v1/platform/schools"


async def test_a_class_teacher_sees_their_school(client: AsyncClient) -> None:
    """Section-scoped staff need their school for the app to know where they work."""
    setup, _owner, _year, _secs, _sec, _kids, th = await att_school(client, pupils=1)
    listed = (await client.get(S, headers=th)).json()["items"]
    assert [s["id"] for s in listed] == [str(setup.jaipur)]
    one = await client.get(f"{S}/{setup.jaipur}", headers=th)
    assert one.status_code == 200, one.text
    other = await client.get(f"{S}/{setup.ajmer}", headers=th)
    assert other.status_code == 404
    # Reading is not changing
    patch = await client.patch(f"{S}/{setup.jaipur}", headers=th, json={"medium": ["hi"]})
    assert patch.status_code == 403
    mine = (await client.get("/api/v1/me/schools", headers=th)).json()["items"]
    assert [s["id"] for s in mine] == [str(setup.jaipur)]


async def test_a_class_teacher_reads_the_school_timetable(client: AsyncClient) -> None:
    setup, owner, year, _secs, _sec, _kids, th = await att_school(client, pupils=1)
    r = await client.put(
        f"{S}/{setup.jaipur}/modules/timetable", headers=owner, json={"enabled": True}
    )
    assert r.status_code == 200, r.text
    T = "/api/v1/timetable"
    assert (
        await client.get(f"{T}/bell-schedules", headers=th, params={"year_id": year["id"]})
    ).status_code == 200
    assert (
        await client.get(f"{T}/timetables", headers=th, params={"year_id": year["id"]})
    ).status_code == 200
    made = await client.post(
        f"{T}/bell-schedules",
        headers=th,
        json={"year_id": year["id"], "name": "Teacher's", "days": [0], "periods": []},
    )
    assert made.status_code in (403, 404)
