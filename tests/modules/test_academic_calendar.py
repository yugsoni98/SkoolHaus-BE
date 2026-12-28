import time
import uuid

from httpx import AsyncClient

from tests.academic_helpers import make_year, trust_with_boards
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for

CAL = "/api/v1/academic/calendar"


async def _entry(client: AsyncClient, h: dict[str, str], **body: object) -> dict[str, object]:
    r = await client.post(f"{CAL}/entries", headers=h, json=body)
    assert r.status_code == 201, r.text
    data: dict[str, object] = r.json()
    return data


async def test_day_answer_for_a_month(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    await client.patch(
        f"/api/v1/platform/schools/{setup.jaipur}", headers=owner, json={"saturdays_off": [2, 4]}
    )
    year = await make_year(client, owner, setup.jaipur)
    y = str(year["id"])
    junior = str(uuid.uuid4())
    await _entry(
        client,
        owner,
        year_id=y,
        kind="holiday",
        start_date="2026-10-02",
        title={"en": "Gandhi Jayanti"},
    )
    await _entry(
        client,
        owner,
        year_id=y,
        kind="vacation",
        start_date="2026-10-19",
        end_date="2026-10-23",
        title={"en": "Diwali break", "hi": "दीपावली अवकाश"},
    )
    await _entry(
        client,
        owner,
        year_id=y,
        kind="working_day",
        start_date="2026-10-24",
        title={"en": "Make-up Saturday"},
    )
    await _entry(
        client,
        owner,
        year_id=y,
        kind="holiday",
        start_date="2026-10-27",
        title={"en": "Board practicals: juniors off"},
        class_ids=[junior],
    )
    await _entry(
        client,
        owner,
        year_id=y,
        kind="exam_window",
        start_date="2026-10-05",
        end_date="2026-10-09",
        title={"en": "Term 1 exams"},
    )

    async def month(class_id: str | None) -> dict[str, dict[str, object]]:
        params = {"year_id": y, "start": "2026-10-01", "end": "2026-10-31"}
        if class_id:
            params["class_id"] = class_id
        r = await client.get(f"{CAL}/days", headers=owner, params=params)
        assert r.status_code == 200, r.text
        return {d["date"][-2:]: d for d in r.json()["items"]}

    senior = await month(None)
    assert senior["01"]["working"] is True
    assert senior["02"]["reason"] == "holiday"
    assert senior["03"]["working"] is True  # 1st Saturday
    assert senior["04"]["reason"] == "weekly_off"  # Sunday
    assert senior["06"]["working"] is True  # exam days are working days
    assert senior["06"]["entries"][0]["kind"] == "exam_window"
    assert senior["10"]["reason"] == "saturday_off"  # 2nd Saturday
    assert senior["21"]["reason"] == "vacation"
    assert senior["24"]["reason"] == "working_day"  # 4th Saturday made a working day
    assert senior["27"]["working"] is True  # the junior holiday isn't theirs
    assert senior["01"]["term_id"] == senior["31"]["term_id"] is not None  # all of term 2
    juniors = await month(junior)
    assert juniors["27"]["reason"] == "holiday"
    working = [d for d, v in senior.items() if v["working"]]
    assert len(working) == 31 - 4 - 1 - 1 - 5  # Sundays, Oct 2, Oct 10, Diwali week


async def test_import_is_all_or_nothing_and_suggestions(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    y = str(year["id"])
    bad = (
        "start_date,end_date,kind,title_en,title_hi\n2026-11-14,,holiday,Children's Day,\n"
        "2026-13-01,,holiday,Bad date,\n2026-12-25,,party,Christmas,\n"
    )
    r = await client.post(
        f"{CAL}/import", headers=owner, json={"year_id": y, "csv": bad, "dry_run": False}
    )
    body = r.json()
    assert (body["valid"], body["saved"]) == (1, 0)
    assert [e["line"] for e in body["errors"]] == [3, 4]
    good = (
        "start_date,end_date,kind,title_en,title_hi\n2026-11-14,,holiday,Children's Day,बाल दिवस\n"
        "2026-12-24,2027-01-01,vacation,Winter break,\n"
    )
    dry = (
        await client.post(f"{CAL}/import", headers=owner, json={"year_id": y, "csv": good})
    ).json()
    assert (dry["valid"], dry["saved"]) == (2, 0)
    done = (
        await client.post(
            f"{CAL}/import", headers=owner, json={"year_id": y, "csv": good, "dry_run": False}
        )
    ).json()
    assert done["saved"] == 2
    listed = (await client.get(f"{CAL}/entries", headers=owner, params={"year_id": y})).json()
    assert {e["title"]["en"] for e in listed} == {"Children's Day", "Winter break"}

    sugg = (await client.get(f"{CAL}/suggestions", headers=owner, params={"year_id": y})).json()
    assert [s["title"]["en"] for s in sugg["items"]] == [
        "Independence Day",
        "Gandhi Jayanti",
        "Republic Day",
    ]
    r = await client.post(
        f"{CAL}/entries",
        headers=owner,
        json={"year_id": y, "kind": "holiday", "start_date": "2027-06-01", "title": {"en": "Late"}},
    )
    assert r.json()["error"]["code"] == "calendar.outside"


async def test_calendar_access_and_speed(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    y = str(year["id"])
    for m in range(4, 13):
        await _entry(
            client,
            owner,
            year_id=y,
            kind="event",
            start_date=f"2026-{m:02d}-15",
            title={"en": f"Event {m}"},
        )
    guardian = bearer(await token_for(setup.org_id, await make_member(setup, "guardian", "self")))
    # Since B3 a guardian reads only the calendars of their children's schools; this one has
    # no child here yet.
    assert (
        await client.get(f"{CAL}/days", headers=guardian, params={"year_id": y})
    ).status_code == 404
    assert (
        await client.post(
            f"{CAL}/entries",
            headers=guardian,
            json={
                "year_id": y,
                "kind": "holiday",
                "start_date": "2026-11-01",
                "title": {"en": "x"},
            },
        )
    ).status_code == 403
    ajmer_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    assert (
        await client.get(f"{CAL}/days", headers=ajmer_admin, params={"year_id": y})
    ).status_code == 404
    times = []
    for _ in range(10):
        t = time.perf_counter()
        r = await client.get(f"{CAL}/days", headers=owner, params={"year_id": y})
        times.append(time.perf_counter() - t)
    assert len(r.json()["items"]) == 365
    assert sorted(times)[8] < 0.05  # a year of answers in under 50 ms
