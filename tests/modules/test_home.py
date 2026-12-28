import uuid

from httpx import AsyncClient
from sqlalchemy import event

from app.core.db.engine import get_engine
from tests.attendance_helpers import att_school, last_weekday, mark, today_ist
from tests.fees_helpers import F
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, add_student

H = "/api/v1/me/home"


async def _family(client: AsyncClient, owner, setup, kids):  # type: ignore[no-untyped-def]
    g = (
        await client.post(
            f"{P}/students/{kids[0]['id']}/guardians",
            headers=owner,
            json={
                "relation": "mother",
                "gets_fee_messages": True,
                "guardian": {
                    "first_name": "Sunita",
                    "last_name": "Verma",
                    "phones": [random_phone()],
                },
            },
        )
    ).json()["items"][0]
    for k in kids[1:]:
        await client.post(
            f"{P}/students/{k['id']}/guardians",
            headers=owner,
            json={"relation": "mother", "guardian_id": g["id"]},
        )
    inv = await client.post(f"{P}/guardians/{g['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


class Count:
    def __init__(self) -> None:
        self.n = 0

    def __call__(self, *a: object, **k: object) -> None:
        self.n += 1


async def _queries(client: AsyncClient, h: dict[str, str]) -> tuple[int, dict]:  # type: ignore[type-arg]
    c = Count()
    eng = get_engine().sync_engine
    event.listen(eng, "before_cursor_execute", c)
    try:
        r = await client.get(H, headers=h)
    finally:
        event.remove(eng, "before_cursor_execute", c)
    assert r.status_code == 200, r.text
    return c.n, r.json()


async def test_parent_home_with_attendance_and_fees(client: AsyncClient) -> None:
    setup, owner, _year, _secs, sec, kids, th = await att_school(client, pupils=3)
    await client.put(
        f"/api/v1/platform/schools/{setup.jaipur}/modules/fees",
        headers=owner,
        json={"enabled": True},
    )
    await client.put(
        f"/api/v1/platform/schools/{setup.jaipur}/modules/comms",
        headers=owner,
        json={"enabled": True},
    )
    parent = await _family(client, owner, setup, kids[:1])
    n1, _one = await _queries(client, parent)
    parent3 = await _family(client, owner, setup, kids)
    await mark(client, th, sec, last_weekday(), {kids[1]["id"]: "A"})
    n3, three = await _queries(client, parent3)
    assert n3 == n1  # the same queries for one child or three
    fam = three["family"]
    assert [c["name"][:5] for c in fam["children"]] == ["Kid00", "Kid01", "Kid02"]
    kid1 = next(c for c in fam["children"] if c["student_id"] == kids[1]["id"])
    if last_weekday() == today_ist():
        assert kid1["attendance"]["today"] == ["A"]
    assert kid1["fees"] == {"overdue": 0, "next_due": None, "open_total": 0}
    assert fam["unread_notices"] == 0
    assert "teaching" not in three
    # timing inside the app
    r = await client.get(H, headers=parent3)
    assert float(r.headers["server-timing"].split("dur=")[1]) < 150


async def test_etag_saves_a_second_download(client: AsyncClient) -> None:
    setup, owner, _year, *_ = await att_school(client, pupils=1)
    url = "/api/v1/academic/subjects"  # a list large enough to compress
    r = await client.get(url, headers=owner, params={"school_id": str(setup.jaipur)})
    assert r.status_code == 200, r.text
    tag = r.headers["etag"]
    assert tag.startswith('W/"')
    assert r.headers["cache-control"] == "private, no-cache"
    url = str(r.request.url)
    again = await client.get(url, headers={**owner, "If-None-Match": tag})
    assert again.status_code == 304
    assert again.content == b""
    gz = await client.get(url, headers={**owner, "Accept-Encoding": "gzip"})
    assert len(r.content) > 1024
    assert gz.headers.get("content-encoding") == "gzip"
    assert gz.headers["etag"] == tag


async def test_teacher_day_lists_registers_to_take(client: AsyncClient) -> None:
    _setup, _owner, _year, _secs, sec, _kids, th = await att_school(client, pupils=2)
    day = (await client.get(H, headers={k: v for k, v in th.items() if k != "X-School-Id"})).json()[
        "teaching"
    ]
    assert day["classes"][0]["section_id"] == sec
    taken = day["classes"][0]["register_taken_today"]
    assert taken is False
    assert day["registers_to_take"] == 1
    today = today_ist()
    if today.weekday() < 5:
        await mark(client, th, sec, today, {})
        later = (
            await client.get(H, headers={k: v for k, v in th.items() if k != "X-School-Id"})
        ).json()["teaching"]
        assert later["registers_to_take"] == 0
    _ = (F, add_student)
