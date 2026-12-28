from datetime import date

from httpx import AsyncClient

from tests.academic_helpers import make_year, trust_with_boards
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for

YEARS = "/api/v1/academic/years"


async def test_board_presets_fill_dates_and_terms(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    cbse = await make_year(client, owner, setup.jaipur)
    assert (cbse["name"], cbse["start_date"], cbse["end_date"]) == (
        "2026-27",
        "2026-04-01",
        "2027-03-31",
    )
    assert [(t["start_date"], t["end_date"]) for t in cbse["terms"]] == [  # type: ignore[union-attr]
        ("2026-04-01", "2026-09-30"),
        ("2026-10-01", "2027-03-31"),
    ]
    state = await make_year(client, owner, setup.ajmer, start=date(2026, 6, 15))
    assert (state["start_date"], state["end_date"]) == ("2026-06-15", "2027-04-30")
    assert state["terms"][0]["start_date"] == "2026-06-15"  # type: ignore[index]


async def test_year_rules(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    await make_year(client, owner, setup.jaipur)
    r = await client.post(
        YEARS,
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "start_date": "2026-10-01",
            "end_date": "2027-08-31",
            "name": "overlap",
        },
    )
    assert r.json()["error"]["code"] == "academic.year_overlap"
    r = await client.post(
        YEARS,
        headers=owner,
        json={"school_id": str(setup.jaipur), "start_date": "2028-04-01", "end_date": "2028-06-30"},
    )
    assert r.json()["error"]["code"] == "academic.year_length"
    r = await client.post(
        YEARS, headers=owner, json={"school_id": str(setup.jaipur), "start_date": "2028-03-15"}
    )
    assert r.json()["error"]["code"] == "academic.early_start"
    r = await client.post(
        YEARS,
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "start_date": "2028-03-15",
            "early_start_reason": "Board exam centre moves us forward this year",
        },
    )
    assert r.status_code == 201
    # The Ajmer branch's years don't collide with Jaipur's.
    await make_year(client, owner, setup.ajmer, start=date(2026, 6, 1))


async def test_activation_closes_the_old_year_and_terms_stay_inside(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    y1 = await make_year(client, owner, setup.jaipur)
    y2 = await make_year(client, owner, setup.jaipur, start=date(2027, 4, 1))
    assert (await client.post(f"{YEARS}/{y1['id']}/activate", headers=owner)).json()[
        "status"
    ] == "active"
    r = await client.post(f"{YEARS}/{y2['id']}/activate", headers=owner)
    assert r.json()["status"] == "active"
    old = (await client.get(f"{YEARS}/{y1['id']}", headers=owner)).json()
    assert old["status"] == "closed"
    assert (await client.patch(f"{YEARS}/{y1['id']}", headers=owner, json={"name": "x"})).json()[
        "error"
    ]["code"] == "academic.year_closed"
    again = await client.post(f"{YEARS}/{y1['id']}/activate", headers=owner)
    assert again.json()["error"]["code"] == "academic.year_status"

    terms = f"{YEARS}/{y2['id']}/terms"
    first = (await client.get(terms, headers=owner)).json()[0]
    r = await client.patch(
        f"{terms}/{first['id']}", headers=owner, json={"start_date": "2027-03-01"}
    )
    assert r.json()["error"]["code"] == "academic.term_dates"
    r = await client.patch(f"{terms}/{first['id']}", headers=owner, json={"end_date": "2027-10-15"})
    assert r.json()["error"]["code"] == "academic.term_overlap"
    r = await client.patch(f"{YEARS}/{y2['id']}", headers=owner, json={"end_date": "2028-02-28"})
    assert r.json()["error"]["code"] == "academic.terms_outside"
    assert (await client.delete(f"{terms}/{first['id']}", headers=owner)).status_code == 409


async def test_year_scope_and_permissions(client: AsyncClient) -> None:
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.ajmer, start=date(2026, 6, 1))
    jaipur_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.jaipur])
        )
    )
    assert (await client.get(f"{YEARS}/{year['id']}", headers=jaipur_admin)).status_code == 404
    assert (
        await client.get(YEARS, headers=jaipur_admin, params={"school_id": str(setup.ajmer)})
    ).status_code == 404
    accountant = bearer(await token_for(setup.org_id, await make_member(setup, "accountant")))
    assert (await client.get(f"{YEARS}/{year['id']}", headers=accountant)).status_code == 200
    r = await client.post(YEARS, headers=accountant, json={"school_id": str(setup.ajmer)})
    assert r.status_code == 403
    grades = (await client.get("/api/v1/academic/grade-levels", headers=accountant)).json()
    assert [g["code"] for g in grades][:4] == ["pp1", "pp2", "pp3", "1"]
    assert {g["code"]: g["stage"] for g in grades}["6"] == "middle"
