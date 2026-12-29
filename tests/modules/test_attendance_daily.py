from httpx import AsyncClient

from tests.attendance_helpers import T, att_school, last_weekday, mark


async def test_daily_counts_marks_per_day(client: AsyncClient) -> None:
    _setup, owner, year, _, sec, kids, th = await att_school(client, pupils=4)
    d1, d2 = last_weekday(back=1), last_weekday()
    r = await mark(
        client,
        th,
        sec,
        d1,
        {kids[0]["id"]: "P", kids[1]["id"]: "A", kids[2]["id"]: "L", kids[3]["id"]: "H"},
    )
    assert r.status_code == 200, r.text
    r = await mark(client, th, sec, d2, {k["id"]: "P" for k in kids})
    assert r.status_code == 200, r.text
    r = await client.get(
        f"{T}/reports/daily",
        headers=owner,
        params={"year_id": year["id"], "start": str(d1), "end": str(d2)},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    first, second = body["items"]
    assert first["date"] == str(d1)
    assert (first["present"], first["absent"], first["late"], first["half_day"]) == (1, 1, 1, 1)
    assert first["marked"] == 4
    assert first["percent"] == 62.5
    assert second["percent"] == 100.0
    assert second["sections_taken"] == 1
    assert body["sections"] >= 1


async def test_daily_limits_the_range_and_scope(client: AsyncClient) -> None:
    _setup, owner, year, _, sec, kids, th = await att_school(client, pupils=1)
    d = last_weekday()
    r = await client.get(
        f"{T}/reports/daily",
        headers=owner,
        params={"year_id": year["id"], "start": "2026-01-01", "end": "2026-12-31"},
    )
    assert r.status_code == 422
    await mark(client, th, sec, d, {kids[0]["id"]: "P"})
    r = await client.get(
        f"{T}/reports/daily",
        headers=th,
        params={"year_id": year["id"], "start": str(d), "end": str(d)},
    )
    # A class teacher sees only their own sections, or nothing if they lack the report code
    assert r.status_code in (200, 403, 404)
    if r.status_code == 200:
        assert r.json()["sections"] == 1
