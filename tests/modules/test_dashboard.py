"""/me/dashboard: real figures for one school, only the parts a person may see."""

from httpx import AsyncClient

from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import add_student, school_year

D = "/api/v1/me/dashboard"


async def test_owner_sees_real_counts_and_nothing_made_up(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client)
    h = {**owner, "X-School-Id": str(setup.jaipur)}
    first = (await client.get(D, headers=h)).json()
    assert first["year"]["id"] == year["id"]
    assert first["students"] == {"scope": "school", "enrolled": 0, "joined_this_month": 0}
    assert first["classes"] == {"classes": 2, "sections": 4}
    # The test organisation has no switchable modules on, so no fee figures and no fee asks
    assert "fees" not in first
    assert all(p["module"] != "fees" for p in first["pending"])

    await add_student(client, h, setup.jaipur, secs["Class 6 A"]["id"])
    await add_student(client, h, setup.jaipur, secs["Class 7 B"]["id"], first="Isha")
    again = (await client.get(D, headers=h)).json()
    assert again["students"]["enrolled"] == 2

    # Ajmer has no active year: counts are there, empty, and there is no year
    ajmer = (await client.get(D, headers={**owner, "X-School-Id": str(setup.ajmer)})).json()
    assert ajmer["year"] is None
    assert ajmer["classes"] == {"classes": 0, "sections": 0}


async def test_needs_a_school_and_shows_only_what_a_role_may_read(client: AsyncClient) -> None:
    setup, owner, _year, _ = await school_year(client)
    r = await client.get(D, headers=owner)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "school.required"

    accountant = await make_member(setup, "accountant", "schools", [setup.jaipur])
    a = bearer(await token_for(setup.org_id, accountant), setup.jaipur)
    seen = (await client.get(D, headers=a)).json()
    # An accountant reads pupils for fees, but not staff records or families' data requests
    assert "students" in seen
    assert "staff" not in seen
    assert all(p["key"] not in ("data_requests", "applications") for p in seen["pending"])
