from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.events.models import OutboxEvent
from tests.attendance_helpers import T, att_school, last_weekday, mark, today_ist
from tests.fees_helpers import staff


async def _events(org_id) -> list[tuple[str, dict]]:  # type: ignore[no-untyped-def, type-arg]
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        rows = (
            await db.execute(
                select(OutboxEvent)
                .where(OutboxEvent.org_id == org_id, OutboxEvent.name.like("student.absen%"))
                .order_by(OutboxEvent.id)
            )
        ).scalars()
        return [(r.name, r.payload) for r in rows]


async def test_whole_class_in_one_call(client: AsyncClient) -> None:
    setup, _owner, _, _secs, sec, kids, th = await att_school(client)
    day = last_weekday()
    empty = (
        await client.get(f"{T}/sections/{sec}/sheet", headers=th, params={"on": str(day)})
    ).json()
    assert (empty["taken"], empty["version"], empty["editable"]) == (False, 0, True)
    assert len(empty["students"]) == 5
    r = await mark(client, th, sec, day, {kids[0]["id"]: "A", kids[1]["id"]: "L"})
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["P"] == 3
    assert r.json()["version"] == 1
    sheet = (
        await client.get(f"{T}/sections/{sec}/sheet", headers=th, params={"on": str(day)})
    ).json()
    assert [s["mark"] for s in sheet["students"]].count("P") == 3
    stale = await mark(client, th, sec, day, {kids[0]["id"]: "P"}, version=0)
    assert stale.json()["error"]["code"] == "attendance.stale"
    fixed = await mark(client, th, sec, day, {kids[1]["id"]: "L"}, version=1)
    assert fixed.json()["version"] == 2
    assert await _events(setup.org_id) == [
        (
            "student.absent",
            {"student_id": kids[0]["id"], "school_id": str(setup.jaipur), "date": str(day)},
        ),
        ("student.absence_withdrawn", {"student_id": kids[0]["id"], "date": str(day)}),
    ]


async def test_rules_for_a_register(client: AsyncClient) -> None:
    setup, owner, _, secs, sec, kids, th = await att_school(client, pupils=2)
    future = await mark(client, th, sec, today_ist() + timedelta(days=1), {})
    assert future.json()["error"]["code"] == "attendance.future"
    t = today_ist()
    sunday = t - timedelta(days=(t.weekday() + 1) % 7 or 7)
    assert sunday.weekday() == 6
    closed = await mark(client, th, sec, sunday, {})
    assert closed.json()["error"]["code"] == "attendance.not_working_day"
    period = await mark(client, th, sec, last_weekday(), {}, period=2)
    assert period.json()["error"]["code"] == "attendance.daily"
    other = secs["Class 6 B"]["id"]
    assert (await mark(client, th, other, last_weekday(), {})).status_code == 404
    from tests.people_helpers import add_student

    outsider = await add_student(client, owner, setup.jaipur, other, "Zed", "Khan")
    stray = await mark(client, th, sec, last_weekday(), {outsider["id"]: "A"})
    assert stray.json()["error"]["code"] == "attendance.not_in_section"
    old = last_weekday(back=4)
    late = await mark(client, th, sec, old, {kids[0]["id"]: "A"})
    assert late.json()["error"]["code"] == "attendance.edit_window"
    ok = await mark(client, owner, sec, old, {kids[0]["id"]: "A"})
    assert ok.status_code == 200, ok.text
    desk = await staff(setup, "front_desk")
    assert (await mark(client, desk, sec, last_weekday(), {})).status_code == 403
    seen = await client.get(f"{T}/sections/{sec}/sheet", headers=desk, params={"on": str(old)})
    assert seen.json()["students"][0]["mark"] in ("A", "P")
