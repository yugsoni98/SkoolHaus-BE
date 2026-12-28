import time

from httpx import AsyncClient

from tests.academic_helpers import make_year, trust_with_boards
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for

A = "/api/v1/academic"


async def test_preset_names_and_the_structure_tree(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    r = await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": year["id"], "from_grade": "pp1", "to_grade": "12", "sections": 3},
    )
    assert r.json()["created"] == {"classes": 15, "sections": 45}
    again = await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": year["id"], "from_grade": "pp1", "to_grade": "12", "sections": 4},
    )
    assert again.json()["created"] == {"classes": 0, "sections": 15}  # only the D sections

    first = await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    tree = first.json()
    names = [c["name"]["en"] for c in tree["classes"]]
    assert names[:4] == ["Nursery", "LKG", "UKG", "Class 1"]
    seven = next(c for c in tree["classes"] if c["grade_level"] == "7")
    assert [s["name"] for s in seven["sections"]] == ["A", "B", "C", "D"]
    assert seven["sections"][0]["display_name"]["en"] == "Class 7 A"
    assert seven["sections"][0]["normal_limit"] == 40
    etag = first.headers["etag"]
    same = await client.get(
        f"{A}/structure", headers={**owner, "If-None-Match": etag}, params={"year_id": year["id"]}
    )
    assert same.status_code == 304

    await client.patch(
        f"{A}/sections/{seven['sections'][3]['id']}", headers=owner, json={"room": "Block B, 204"}
    )
    changed = await client.get(
        f"{A}/structure", headers={**owner, "If-None-Match": etag}, params={"year_id": year["id"]}
    )
    assert changed.status_code == 200
    assert changed.headers["etag"] != etag

    times = []
    for _ in range(20):
        t = time.perf_counter()
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
        times.append(time.perf_counter() - t)
    assert len([s for c in tree["classes"] for s in c["sections"]]) == 60
    assert sorted(times)[18] < 0.1  # 60 sections in under 100 ms at p95


async def test_section_rules_streams_and_houses(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    eleven = (
        await client.post(
            f"{A}/classes", headers=owner, json={"year_id": year["id"], "grade_level": "11"}
        )
    ).json()
    six = (
        await client.post(
            f"{A}/classes", headers=owner, json={"year_id": year["id"], "grade_level": "6"}
        )
    ).json()
    dup = await client.post(
        f"{A}/classes", headers=owner, json={"year_id": year["id"], "grade_level": "6"}
    )
    assert dup.json()["error"]["code"] == "academic.class_exists"
    sci = (
        await client.post(
            f"{A}/streams",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "code": "SCI-PCM",
                "name": {"en": "Science with Mathematics"},
            },
        )
    ).json()
    r = await client.post(
        f"{A}/sections",
        headers=owner,
        json={"class_id": eleven["id"], "name": "Science", "stream_id": sci["id"], "medium": "en"},
    )
    assert r.status_code == 201, r.text
    bad = await client.post(
        f"{A}/sections",
        headers=owner,
        json={"class_id": six["id"], "name": "A", "stream_id": sci["id"]},
    )
    assert bad.json()["error"]["code"] == "academic.stream_grade"
    over = await client.post(
        f"{A}/sections",
        headers=owner,
        json={"class_id": six["id"], "name": "A", "normal_limit": 40, "hard_limit": 50},
    )
    assert over.json()["error"]["code"] == "academic.section_limits"
    a = (
        await client.post(f"{A}/sections", headers=owner, json={"class_id": six["id"], "name": "A"})
    ).json()
    house = await client.post(
        f"{A}/houses",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "name": {"en": "Tagore", "hi": "टैगोर"},
            "colour": "#c62828",
        },
    )
    assert house.json()["colour"] == "#C62828"
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    assert [h["name"]["en"] for h in tree["houses"]] == ["Tagore"]
    assert tree["streams"][0]["code"] == "SCI-PCM"

    # A planning year allows deletes; the active year asks to close instead.
    await client.post(f"{A}/years/{year['id']}/activate", headers=owner)
    r = await client.delete(f"{A}/sections/{a['id']}", headers=owner)
    assert r.json()["error"]["code"] == "academic.close_instead"
    closed = await client.patch(f"{A}/sections/{a['id']}", headers=owner, json={"status": "closed"})
    assert closed.json()["status"] == "closed"


async def test_section_custom_fields_and_calendar_target(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    await client.post(
        "/api/v1/platform/custom-fields",
        headers=owner,
        json={
            "entity": "section",
            "key": "wing",
            "label": {"en": "Wing"},
            "field_type": "single_choice",
            "rules": {
                "choices": [
                    {"value": "north", "label": {"en": "North"}},
                    {"value": "south", "label": {"en": "South"}},
                ]
            },
        },
    )
    nine = (
        await client.post(
            f"{A}/classes", headers=owner, json={"year_id": year["id"], "grade_level": "9"}
        )
    ).json()
    bad = await client.post(
        f"{A}/sections",
        headers=owner,
        json={"class_id": nine["id"], "name": "A", "custom": {"wing": "east"}},
    )
    assert bad.status_code == 422
    sec = (
        await client.post(
            f"{A}/sections",
            headers=owner,
            json={"class_id": nine["id"], "name": "A", "custom": {"wing": "north"}},
        )
    ).json()
    assert sec["custom"] == {"wing": "north"}
    await client.post(
        f"{A}/calendar/entries",
        headers=owner,
        json={
            "year_id": year["id"],
            "kind": "holiday",
            "start_date": "2026-11-02",
            "title": {"en": "Class 9 trip"},
            "class_ids": [nine["id"]],
        },
    )
    day = (
        await client.get(
            f"{A}/calendar/days",
            headers=owner,
            params={
                "year_id": year["id"],
                "start": "2026-11-02",
                "end": "2026-11-02",
                "section_id": sec["id"],
            },
        )
    ).json()["items"][0]
    assert day["reason"] == "holiday"


async def test_structure_scope(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    ajmer_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    assert (
        await client.get(f"{A}/structure", headers=ajmer_admin, params={"year_id": year["id"]})
    ).status_code == 404
    front = bearer(await token_for(setup.org_id, await make_member(setup, "front_desk")))
    assert (
        await client.get(f"{A}/structure", headers=front, params={"year_id": year["id"]})
    ).status_code == 200
    assert (
        await client.post(
            f"{A}/classes", headers=front, json={"year_id": year["id"], "grade_level": "1"}
        )
    ).status_code == 403
