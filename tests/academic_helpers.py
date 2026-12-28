"""A trust with CBSE Jaipur and state-board Ajmer, ready for academic tests."""

from datetime import date

from httpx import AsyncClient

from tests.access_helpers import OrgSetup, make_org_setup
from tests.identity_helpers import bearer, token_for


async def trust_with_boards(client: AsyncClient) -> tuple[OrgSetup, dict[str, str]]:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    for school, board in ((setup.jaipur, "cbse"), (setup.ajmer, "state")):
        r = await client.patch(
            f"/api/v1/platform/schools/{school}",
            headers=owner,
            json={"board_affiliations": [{"board": board}]},
        )
        assert r.status_code == 200, r.text
    return setup, owner


async def make_year(
    client: AsyncClient,
    h: dict[str, str],
    school: object,
    start: date = date(2026, 4, 1),
    **kw: object,
) -> dict[str, object]:
    r = await client.post(
        "/api/v1/academic/years",
        headers=h,
        json={"school_id": str(school), "start_date": str(start), **kw},
    )
    assert r.status_code == 201, r.text
    data: dict[str, object] = r.json()
    return data
