"""A week of attendance for one class, and the speed check: 45 pupils in one call."""

import csv
import io

from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.events.models import OutboxEvent
from tests.attendance_helpers import T, att_school, last_weekday, mark


async def test_45_pupils_in_one_call_quickly(client: AsyncClient) -> None:
    _setup, _owner, _, _, sec, kids, th = await att_school(client, pupils=45)
    day = last_weekday()
    absent = {k["id"]: "A" for k in kids[:4]}
    first = await mark(client, th, sec, day, absent)
    assert first.status_code == 200, first.text
    assert first.json()["students"] == 45
    best = 9.0
    version = 1
    for _ in range(3):  # a correction each time; best of three
        r = await mark(client, th, sec, day, {**absent, kids[5]["id"]: "L"}, version=version)
        assert r.status_code == 200, r.text
        version = r.json()["version"]
        best = min(best, float(r.headers["server-timing"].split("dur=")[1]) / 1000)
    read = await client.get(f"{T}/sections/{sec}/sheet", headers=th, params={"on": str(day)})
    read_s = float(read.headers["server-timing"].split("dur=")[1]) / 1000
    assert best < 0.8, best
    assert read_s < 0.8, read_s


async def test_a_week_of_registers(client: AsyncClient) -> None:
    setup, owner, year, _, sec, kids, th = await att_school(client, pupils=6)
    days = sorted(last_weekday(back=n) for n in range(5))
    for n, d in enumerate(days):
        marks = {kids[0]["id"]: "A"}  # kid 0 is away all week
        if n % 2:
            marks[kids[1]["id"]] = "A"
        r = await mark(client, owner, sec, d, marks)
        assert r.status_code == 200, r.text
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        alerts = (
            await db.execute(
                select(func.count()).where(
                    OutboxEvent.org_id == setup.org_id, OutboxEvent.name == "student.absent"
                )
            )
        ).scalar_one()
    assert alerts == 5 + 2
    rep = await client.get(f"{T}/reports/shortage", headers=owner, params={"year_id": year["id"]})
    rows = list(csv.reader(io.StringIO(rep.content.decode("utf-8-sig"))))
    assert [r[0][:5] for r in rows[1:]] == ["Kid00", "Kid01"]
    assert rows[1][7] == "0.0"
    s = (await client.get(f"{T}/students/{kids[1]['id']}/summary", headers=th)).json()
    assert (s["teaching_days"], s["present_days"]) == (5, 3.0)
