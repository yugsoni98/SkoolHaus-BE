from datetime import date

from httpx import AsyncClient

from tests.academic_helpers import make_year, trust_with_boards
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for

A = "/api/v1/academic"


async def _filled_year(
    client: AsyncClient,
    owner: dict[str, str],
    school: object,
    start: date,
    board: str,
    grades: tuple[str, str],
):  # type: ignore[no-untyped-def]
    year = await make_year(client, owner, school, start=start, board=board)
    await client.post(f"{A}/subjects/preset", headers=owner, json={"school_id": str(school)})
    await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": year["id"], "from_grade": grades[0], "to_grade": grades[1], "sections": 2},
    )
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    for c in tree["classes"]:
        if c["grade_level"] not in ("11", "12"):
            await client.post(f"{A}/classes/{c['id']}/plan/preset", headers=owner)
    return year, tree


async def test_rollover_dry_run_matches_and_runs_once(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year, tree = await _filled_year(
        client, owner, setup.jaipur, date(2026, 4, 1), "cbse", ("9", "12")
    )
    yid = year["id"]
    await client.post(
        f"{A}/calendar/entries",
        headers=owner,
        json={
            "year_id": yid,
            "kind": "holiday",
            "title": {"en": "Independence Day"},
            "start_date": "2026-08-15",
            "repeats_yearly": True,
        },
    )
    await client.post(
        f"{A}/calendar/entries",
        headers=owner,
        json={
            "year_id": yid,
            "kind": "holiday",
            "title": {"en": "Diwali"},
            "start_date": "2026-11-08",
        },
    )  # moves every year, so it isn't copied
    sections = {s["display_name"]["en"]: s["id"] for c in tree["classes"] for s in c["sections"]}
    teacher = await make_member(setup, "class_teacher", "sections")
    r = await client.post(
        f"{A}/teaching-assignments",
        headers=owner,
        json={
            "section_id": sections["Class 10 A"],
            "account_id": str(teacher),
            "kind": "class_teacher",
            "valid_from": "2026-04-01",
        },
    )
    assert r.status_code == 201, r.text

    url = f"{A}/years/{yid}/rollover"
    dry = (await client.post(url, headers=owner, json={})).json()
    assert dry["created"] is False
    assert dry["new_year_id"] is None
    assert dry["year"] == {"name": "2027-28", "start_date": "2027-04-01", "end_date": "2028-03-31"}
    assert dry["counts"]["classes"] == 4
    assert dry["counts"]["sections"] == 8
    assert dry["counts"]["calendar_entries"] == 1
    assert dry["counts"]["teaching_assignments"] == 1
    assert [p["leaves"] for p in dry["promotion"]] == [False, False, False, True]
    assert (
        await client.get(f"{A}/years", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json().__len__() == 1  # nothing written

    real = (await client.post(url, headers=owner, json={"dry_run": False})).json()
    assert real["created"] is True
    assert real["counts"] == dry["counts"]
    new_id = real["new_year_id"]
    again = (await client.post(url, headers=owner, json={"dry_run": False})).json()
    assert again["created"] is False
    assert again["new_year_id"] == new_id

    new_tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": new_id})
    ).json()
    assert [c["name"]["en"] for c in new_tree["classes"]] == [
        c["name"]["en"] for c in tree["classes"]
    ]
    new_ten = next(c for c in new_tree["classes"] if c["grade_level"] == "10")
    plan = (await client.get(f"{A}/classes/{new_ten['id']}/plan", headers=owner)).json()
    assert len(plan["lines"]) > 0
    entries = (
        await client.get(f"{A}/calendar/entries", headers=owner, params={"year_id": new_id})
    ).json()
    assert [(e["title"]["en"], e["start_date"]) for e in entries] == [
        ("Independence Day", "2027-08-15")
    ]
    moves = (await client.get(f"{A}/years/{new_id}/promotion-map", headers=owner)).json()
    leaving = [m for m in moves["items"] if m["leaves"]]
    assert len(moves["items"]) == 4
    assert len(leaving) == 1
    assert leaving[0]["to_class_id"] is None
    new_years = (
        await client.get(f"{A}/years", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()
    assert {y["status"] for y in new_years if y["id"] == new_id} == {"planning"}


async def test_rollover_options_and_access(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year, tree = await _filled_year(
        client, owner, setup.jaipur, date(2026, 4, 1), "cbse", ("6", "6")
    )
    skip = tree["classes"][0]["sections"][1]["id"]
    r = await client.post(
        f"{A}/years/{year['id']}/rollover",
        headers=owner,
        json={
            "dry_run": False,
            "copy_teachers": False,
            "skip_section_ids": [skip],
            "start_date": "2027-04-01",
            "end_date": "2028-03-31",
            "name": "2027-28",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["sections"] == 1
    bad = await client.post(
        f"{A}/years/{r.json()['new_year_id']}/rollover",
        headers=owner,
        json={"start_date": "2027-06-01"},
    )
    assert bad.json()["error"]["code"] == "academic.rollover_dates"
    teacher = bearer(
        await token_for(setup.org_id, await make_member(setup, "class_teacher", "sections"))
    )
    assert (
        await client.post(f"{A}/years/{year['id']}/rollover", headers=teacher, json={})
    ).status_code == 403


async def test_two_branch_trust_through_the_api(client: AsyncClient) -> None:
    """Jaipur on CBSE from April, Ajmer on the state board from June: each branch gets its
    own year, classes and calendar, and each branch admin sees only their own."""
    setup, owner = await trust_with_boards(client)
    jy, _ = await _filled_year(client, owner, setup.jaipur, date(2026, 4, 1), "cbse", ("1", "5"))
    ay, _ = await _filled_year(client, owner, setup.ajmer, date(2026, 6, 15), "state", ("1", "8"))
    assert (jy["start_date"], ay["start_date"]) == ("2026-04-01", "2026-06-15")
    jaipur_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.jaipur])
        ),
        setup.jaipur,
    )
    ajmer_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        ),
        setup.ajmer,
    )
    mine = (
        await client.get(f"{A}/structure", headers=jaipur_admin, params={"year_id": jy["id"]})
    ).json()
    assert len(mine["classes"]) == 5
    assert (
        await client.get(f"{A}/structure", headers=jaipur_admin, params={"year_id": ay["id"]})
    ).status_code == 404
    assert (
        await client.get(f"{A}/structure", headers=ajmer_admin, params={"year_id": ay["id"]})
    ).json()["classes"].__len__() == 8
    assert (
        await client.post(f"{A}/years/{ay['id']}/rollover", headers=jaipur_admin, json={})
    ).status_code == 404
    rolled = (
        await client.post(
            f"{A}/years/{ay['id']}/rollover", headers=ajmer_admin, json={"dry_run": False}
        )
    ).json()
    assert rolled["year"]["start_date"] == "2027-06-15"
    owner_view = (
        await client.get(f"{A}/years", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()
    assert [y["id"] for y in owner_view] == [jy["id"]]  # Ajmer's rollover left Jaipur alone
