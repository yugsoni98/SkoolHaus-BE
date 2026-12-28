from httpx import AsyncClient

from tests.access_helpers import make_member
from tests.admissions_helpers import AD, apply, open_cycle
from tests.identity_helpers import bearer, random_phone, token_for


async def test_seat_plan_works_out_rte_seats(client: AsyncClient) -> None:
    _setup, owner, year, _, cycle = await open_cycle(client)
    url = f"{AD}/cycles/{cycle['id']}/seats"
    r = await client.put(
        url,
        headers=owner,
        json={
            "seats": [
                {"grade_level": "1", "total_seats": 42},
                {"grade_level": "2", "total_seats": 5},
            ]
        },
    )
    items = {i["grade_level"]: i for i in r.json()["items"]}
    assert items["1"]["rte_seats"] == 11  # 25% of 42 is 10.5, rounded up
    assert items["1"]["general_seats"] == 31
    assert items["2"]["rte_seats"] == 0  # class 2 isn't an entry class
    bad = await client.put(
        url,
        headers=owner,
        json={"seats": [{"grade_level": "1", "total_seats": 42, "rte_seats": 8}]},
    )
    assert bad.json()["error"]["code"] == "admissions.rte_reason"
    ok = await client.put(
        url,
        headers=owner,
        json={
            "seats": [
                {
                    "grade_level": "1",
                    "total_seats": 42,
                    "rte_seats": 12,
                    "rte_reason": "District office allotted 12 seats this year",
                }
            ]
        },
    )
    assert {i["grade_level"]: i["rte_seats"] for i in ok.json()["items"]}["1"] == 12
    second = await client.post(
        f"{AD}/cycles",
        headers=owner,
        json={
            "year_id": year["id"],
            "name": "Second cycle",
            "opens_on": year["start_date"],
            "closes_on": year["end_date"],
        },
    )
    opened = await client.patch(
        f"{AD}/cycles/{second.json()['id']}", headers=owner, json={"status": "open"}
    )
    assert opened.json()["error"]["code"] == "admissions.cycle_open"


async def test_application_rules_age_fix_window_reasons_and_seats(client: AsyncClient) -> None:
    _setup, owner, _, _, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 4}]
    )  # 1 RTE seat, 3 general
    young = await apply(client, owner, cycle["id"], birth="2020-09-01", first="Tiny")
    assert young["age"]["ok"] is False
    assert young["application_number"].startswith("J1/APP/")
    st = f"{AD}/applications/{young['id']}/status"
    r = await client.post(st, headers=owner, json={"to": "verified"})
    assert r.json()["error"]["code"] == "admissions.age_below_minimum"

    a = await apply(client, owner, cycle["id"])
    st = f"{AD}/applications/{a['id']}/status"
    r = await client.post(st, headers=owner, json={"to": "needs_fixing"})
    assert r.json()["error"]["code"] == "admissions.defect_note"
    r = await client.post(
        st, headers=owner, json={"to": "needs_fixing", "note": "Birth certificate is unreadable"}
    )
    assert r.json()["defect_due"] is not None
    r = await client.post(st, headers=owner, json={"to": "rejected", "note": "Incomplete"})
    assert r.json()["error"]["code"] == "admissions.fix_window_open"
    await client.post(st, headers=owner, json={"to": "submitted", "note": "New copy given"})
    r = await client.post(st, headers=owner, json={"to": "rejected"})
    assert r.json()["error"]["code"] == "admissions.reject_reason"
    await client.post(st, headers=owner, json={"to": "verified"})
    r = await client.post(st, headers=owner, json={"to": "offered"})
    assert r.json()["status"] == "offered"
    history = (await client.get(f"{AD}/applications/{a['id']}", headers=owner)).json()["history"]
    assert [h["to"] for h in history] == [
        "submitted",
        "needs_fixing",
        "submitted",
        "verified",
        "offered",
    ]

    # Fill the general seats, then the next one waits.
    for name in ("B", "C"):
        x = await apply(client, owner, cycle["id"], first=name)
        for to in ("verified", "offered"):
            await client.post(f"{AD}/applications/{x['id']}/status", headers=owner, json={"to": to})
    late = await apply(client, owner, cycle["id"], first="Late")
    await client.post(
        f"{AD}/applications/{late['id']}/status", headers=owner, json={"to": "verified"}
    )
    r = await client.post(
        f"{AD}/applications/{late['id']}/status", headers=owner, json={"to": "offered"}
    )
    assert r.json()["error"]["code"] == "admissions.no_seat"
    r = await client.post(
        f"{AD}/applications/{late['id']}/status", headers=owner, json={"to": "waitlisted"}
    )
    assert r.json()["status"] == "waitlisted"
    seats = (await client.get(f"{AD}/cycles/{cycle['id']}/seats", headers=owner)).json()
    assert seats["items"][0]["general_filled"] == 3


async def test_no_screening_below_class_9_and_front_desk_limits(client: AsyncClient) -> None:
    setup, owner, _, _, cycle = await open_cycle(
        client,
        grades=("1", "9"),
        seats=[{"grade_level": "1", "total_seats": 40}, {"grade_level": "9", "total_seats": 10}],
    )
    one = await apply(client, owner, cycle["id"])
    r = await client.post(
        f"{AD}/applications/{one['id']}/assessment",
        headers=owner,
        json={"note": "Reading test", "score": 70},
    )
    assert r.json()["error"]["code"] == "admissions.screening_not_allowed"
    nine = await apply(client, owner, cycle["id"], grade="9", birth="2012-02-02")
    r = await client.post(
        f"{AD}/applications/{nine['id']}/assessment",
        headers=owner,
        json={"note": "Entrance test", "score": 81},
    )
    assert r.json()["assessment"]["score"] == 81

    desk = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "front_desk", "schools", [setup.jaipur])
        )
    )
    e = await client.post(
        f"{AD}/enquiries",
        headers=desk,
        json={
            "cycle_id": cycle["id"],
            "child_name": "Kian",
            "grade_level": "1",
            "guardian_name": "Amit",
            "phone": random_phone(),
            "source": "website",
        },
    )
    assert e.status_code == 201, e.text
    app = await apply(client, desk, cycle["id"], first="Kian", enquiry_id=e.json()["id"])
    await client.post(
        f"{AD}/applications/{app['id']}/status", headers=desk, json={"to": "verified"}
    )
    r = await client.post(
        f"{AD}/applications/{app['id']}/status", headers=desk, json={"to": "offered"}
    )
    assert r.status_code == 403
    funnel = (await client.get(f"{AD}/cycles/{cycle['id']}/funnel", headers=owner)).json()
    assert funnel["enquiries"] == 1
    assert funnel["converted"] == 1
    assert funnel["applications"]["verified"] == 1
    ajmer = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    assert (await client.get(f"{AD}/applications/{app['id']}", headers=ajmer)).status_code == 404
