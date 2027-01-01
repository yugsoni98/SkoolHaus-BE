import itertools
from collections import Counter, defaultdict
from datetime import timedelta

from httpx import AsyncClient

from tests.access_helpers import make_member, switch_on
from tests.attendance_helpers import today_ist
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import A, school_year

TT = "/api/v1/timetable"
PPW = [8, 6, 6, 6, 6]
BELLS = [
    {"n": 1, "start": "08:00", "end": "08:40"},
    {"n": 2, "start": "08:40", "end": "09:20"},
    {"n": 3, "start": "09:20", "end": "10:00"},
    {"break": "Recess", "start": "10:00", "end": "10:20"},
    {"n": 4, "start": "10:20", "end": "11:00"},
    {"n": 5, "start": "11:00", "end": "11:40"},
    {"n": 6, "start": "11:40", "end": "12:20"},
    {"n": 7, "start": "12:20", "end": "13:00"},
    {"n": 8, "start": "13:00", "end": "13:40"},
]


async def tt_school(client: AsyncClient):  # type: ignore[no-untyped-def]
    """Classes 6 and 7, two sections each, five subjects a week, a teacher per subject
    across all four sections, and a default bell schedule."""
    setup, owner, year, secs = await school_year(client)
    await switch_on(setup.org_id, setup.jaipur, "timetable")
    owner = {**owner, "X-School-Id": str(setup.jaipur)}
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    teachers: dict[str, str] = {}
    subjects: list[str] = []
    for c in tree["classes"]:
        plan = (await client.get(f"{A}/classes/{c['id']}/plan", headers=owner)).json()
        comp = [ln for ln in plan["lines"] if ln["requirement"] == "compulsory"]
        lines = [
            {
                "subject_id": ln["subject_id"],
                "requirement": "compulsory",
                "language_slot": ln["language_slot"],
                "periods_per_week": PPW[i],
            }
            for i, ln in enumerate(comp[:5])
        ]
        r = await client.put(
            f"{A}/classes/{c['id']}/plan",
            headers=owner,
            json={"groups": [], "lines": lines, "allow_problems": True},
        )
        assert r.status_code == 200, r.text
        for ln in lines:
            if ln["subject_id"] not in teachers:
                teachers[ln["subject_id"]] = str(
                    await make_member(setup, "subject_teacher", "sections")
                )
                subjects.append(ln["subject_id"])
        for s in c["sections"]:
            for ln in lines:
                r = await client.post(
                    f"{A}/teaching-assignments",
                    headers=owner,
                    json={
                        "section_id": s["id"],
                        "account_id": teachers[ln["subject_id"]],
                        "subject_id": ln["subject_id"],
                        "kind": "subject_teacher",
                        "valid_from": year["start_date"],
                    },
                )
                assert r.status_code == 201, r.text
    b = await client.post(
        f"{TT}/bell-schedules",
        headers=owner,
        json={"year_id": year["id"], "name": "Summer", "periods": BELLS},
    )
    assert b.status_code == 201, b.text
    return setup, owner, year, secs, teachers, subjects


async def test_bell_schedule_rules(client: AsyncClient) -> None:
    setup, owner, year, *_ = await school_year(client)
    await switch_on(setup.org_id, setup.jaipur, "timetable")
    owner = {**owner, "X-School-Id": str(setup.jaipur)}
    bad = await client.post(
        f"{TT}/bell-schedules",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": "x",
            "periods": [{"n": 1, "start": "09:00", "end": "08:00"}],
        },
    )
    assert bad.json()["error"]["code"] == "timetable.times"
    dup = await client.post(
        f"{TT}/bell-schedules",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": "x",
            "periods": [
                {"n": 1, "start": "08:00", "end": "08:40"},
                {"n": 1, "start": "08:40", "end": "09:20"},
            ],
        },
    )
    assert dup.json()["error"]["code"] == "timetable.numbers"


async def test_generated_timetable_keeps_every_rule(client: AsyncClient) -> None:
    _setup, owner, year, secs, _teachers, subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    r = await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["lessons"], out["unplaced"]) == (4 * sum(PPW), 0), out["notes"]
    grid = (await client.get(f"{TT}/timetables/{tt['id']}", headers=owner)).json()
    slots = grid["slots"]
    assert len(slots) == 4 * sum(PPW)
    per_section = Counter((s["section_id"], s["subject_id"]) for s in slots)
    for sid, n in zip(subjects, PPW, strict=True):
        for sec in ("Class 6 A", "Class 6 B", "Class 7 A", "Class 7 B"):
            assert per_section[(secs[sec]["id"], sid)] == n
    assert max(Counter((s["section_id"], s["day"], s["period"]) for s in slots).values()) == 1
    assert max(Counter((s["teacher_id"], s["day"], s["period"]) for s in slots).values()) == 1
    assert max(Counter((s["teacher_id"], s["day"]) for s in slots).values()) <= 6
    assert max(Counter((s["section_id"], s["subject_id"], s["day"]) for s in slots).values()) <= 2
    runs: dict[tuple[str, int], list[int]] = defaultdict(list)
    for s in slots:
        runs[(s["teacher_id"], s["day"])].append(s["period"])
    for ps in runs.values():
        ps.sort()
        longest = run = 1
        for a, b in itertools.pairwise(ps):
            run = run + 1 if b == a + 1 else 1
            longest = max(longest, run)
        assert longest <= 3


async def test_hand_edits_publish_and_substitutions(client: AsyncClient) -> None:
    setup, owner, year, secs, teachers, subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    a6, b6 = secs["Class 6 A"]["id"], secs["Class 6 B"]["id"]
    t0 = teachers[subjects[0]]
    lock = await client.put(
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={"section_id": a6, "day": 0, "period": 1, "subject_id": subjects[0], "teacher_id": t0},
    )
    assert lock.status_code == 200, lock.text
    clash = await client.put(
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={"section_id": b6, "day": 0, "period": 1, "subject_id": subjects[0], "teacher_id": t0},
    )
    assert clash.json()["error"]["code"] == "timetable.clash"
    assert clash.json()["error"]["details"]["clashes"][0]["kind"] == "teacher_busy"
    no_period = await client.put(
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={"section_id": b6, "day": 6, "period": 1, "subject_id": subjects[0]},
    )
    assert no_period.json()["error"]["code"] == "timetable.no_such_period"
    await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    grid = (
        await client.get(f"{TT}/timetables/{tt['id']}", headers=owner, params={"section_id": a6})
    ).json()
    first = [s for s in grid["slots"] if s["day"] == 0 and s["period"] == 1]
    assert first[0]["locked"] is True
    assert first[0]["subject_id"] == subjects[0]
    pub = await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)
    assert pub.json()["status"] == "published"
    me = bearer(await token_for(setup.org_id, __import__("uuid").UUID(t0)))
    week = (await client.get("/api/v1/me/timetable", headers=me)).json()["teaching"]
    assert len(week["slots"]) == 4 * PPW[0]
    # t0 is away next Monday: the suggestions offer free teachers for each of t0's periods
    today = today_ist()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    sug = (
        await client.get(
            f"{TT}/substitutions/suggest",
            headers=owner,
            params={"year_id": year["id"], "on": str(monday), "teacher_id": t0},
        )
    ).json()["periods"]
    assert sug
    assert all(p["candidates"] for p in sug)
    p = sug[0]
    cand = p["candidates"][0]["teacher_id"]
    made = await client.post(
        f"{TT}/substitutions",
        headers=owner,
        json={
            "date": str(monday),
            "slot_id": p["slot_id"],
            "substitute_id": cand,
            "reason": "Training",
        },
    )
    assert made.status_code == 201, made.text
    slots = (await client.get(f"{TT}/timetables/{tt['id']}", headers=owner)).json()["slots"]
    teaching_then = next(
        x["teacher_id"]
        for x in slots
        if x["day"] == 0 and x["period"] == p["period"] and x["teacher_id"] != t0
    )
    taken = await client.post(
        f"{TT}/substitutions",
        headers=owner,
        json={"date": str(monday), "slot_id": p["slot_id"], "substitute_id": teaching_then},
    )
    assert taken.json()["error"]["code"] == "timetable.clash"
    listed = (
        await client.get(
            f"{TT}/substitutions",
            headers=owner,
            params={"school_id": str(setup.jaipur), "on": str(monday)},
        )
    ).json()["items"]
    assert listed[0]["substitute_id"] == cand
    teacher = bearer(await token_for(setup.org_id, __import__("uuid").UUID(t0)), setup.jaipur)
    assert (
        await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=teacher)
    ).status_code == 403


async def test_list_timetables_of_a_year(client: AsyncClient) -> None:
    _setup, owner, year, _secs, _teachers, _subjects = await tt_school(client)
    first = await client.post(
        f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 2"}
    )
    assert second.status_code == 201, second.text
    r = await client.get(f"{TT}/timetables", headers=owner, params={"year_id": year["id"]})
    assert r.status_code == 200, r.text
    names = [t["name"] for t in r.json()["items"]]
    assert names == ["Term 2", "Term 1"]
    assert all(t["status"] == "draft" for t in r.json()["items"])


async def test_the_live_timetable_changes_only_by_publishing(client: AsyncClient) -> None:
    import uuid

    from sqlalchemy import select

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.core.events.models import OutboxEvent

    setup, owner, year, _secs, teachers, subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    assert (await client.post(f"{TT}/timetables/{tt['id']}/publish", headers=owner)).json()[
        "status"
    ] == "published"
    live = f"{TT}/timetables/{tt['id']}"
    before = (await client.get(live, headers=owner)).json()["slots"]
    t0 = teachers[subjects[0]]
    today = today_ist()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    sug = (
        await client.get(
            f"{TT}/substitutions/suggest",
            headers=owner,
            params={"year_id": year["id"], "on": str(monday), "teacher_id": t0},
        )
    ).json()["periods"]
    covered = []
    for p in sug[:2]:
        r = await client.post(
            f"{TT}/substitutions",
            headers=owner,
            json={
                "date": str(monday),
                "slot_id": p["slot_id"],
                "substitute_id": p["candidates"][0]["teacher_id"],
            },
        )
        assert r.status_code == 201, r.text
        covered.append(p)

    # an edit of the published timetable goes into a draft copy of it
    gone = next(s for s in before if s["id"] == covered[0]["slot_id"])
    r = await client.request(
        "DELETE",
        f"{live}/slots",
        headers=owner,
        json={k: gone[k] for k in ("section_id", "day", "period", "subject_id")},
    )
    assert r.status_code == 200, r.text
    draft_id = r.json()["timetable_id"]
    assert draft_id != tt["id"]
    assert (r.json()["timetable_status"], r.json()["deleted"]) == ("draft", 1)
    assert (await client.get(live, headers=owner)).json()["slots"] == before
    listed = (
        await client.get(f"{TT}/timetables", headers=owner, params={"year_id": year["id"]})
    ).json()["items"]
    draft = next(x for x in listed if x["id"] == draft_id)
    assert (draft["status"], draft["based_on_id"]) == ("draft", tt["id"])
    # a second edit goes to the same draft: the period back, then out again
    r = await client.put(
        f"{live}/slots",
        headers=owner,
        json={
            "section_id": gone["section_id"],
            "day": gone["day"],
            "period": gone["period"],
            "subject_id": gone["subject_id"],
        },
    )
    assert r.json()["timetable_id"] == draft_id, r.text
    r = await client.request(
        "DELETE",
        f"{live}/slots",
        headers=owner,
        json={k: gone[k] for k in ("section_id", "day", "period", "subject_id")},
    )
    assert r.json()["timetable_id"] == draft_id
    # teachers and families still see the published one; the cover still stands
    subs = (
        await client.get(
            f"{TT}/substitutions",
            headers=owner,
            params={"school_id": str(setup.jaipur), "on": str(monday)},
        )
    ).json()["items"]
    assert len(subs) == 2

    # publishing the draft needs the publish permission
    teacher = bearer(await token_for(setup.org_id, uuid.UUID(t0)), setup.jaipur)
    assert (
        await client.post(f"{TT}/timetables/{draft_id}/publish", headers=teacher)
    ).status_code == 403
    r = await client.post(f"{TT}/timetables/{draft_id}/publish", headers=owner)
    assert r.json()["status"] == "published"
    # cover for the removed period is cancelled; the other moves to the new timetable
    subs = (
        await client.get(
            f"{TT}/substitutions",
            headers=owner,
            params={"school_id": str(setup.jaipur), "on": str(monday)},
        )
    ).json()["items"]
    assert [s["period"] for s in subs] == [covered[1]["period"]]
    new_slots = (await client.get(f"{TT}/timetables/{draft_id}", headers=owner)).json()["slots"]
    assert not any(s["id"] == covered[1]["slot_id"] for s in new_slots)
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        names = list(
            (
                await db.execute(
                    select(OutboxEvent.payload).where(
                        OutboxEvent.org_id == setup.org_id,
                        OutboxEvent.name == "timetable.substitution_cancelled",
                    )
                )
            ).scalars()
        )
    assert [n["period"] for n in names] == [covered[0]["period"]]
    # the old one is archived and can't change
    old = await client.put(
        f"{live}/slots",
        headers=owner,
        json={k: gone[k] for k in ("section_id", "day", "period", "subject_id")},
    )
    assert old.json()["error"]["code"] == "timetable.archived"
