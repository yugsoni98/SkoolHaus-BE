import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import unit_of_work
from app.core.events.models import OutboxEvent
from app.modules.platform import service
from tests.access_helpers import make_member, make_org_setup
from tests.factories import make_school
from tests.identity_helpers import bearer, token_for


async def test_create_org_and_school_emit_events(db: AsyncSession) -> None:
    org = await service.create_organisation(db, "Test Trust", "trust")
    school = await service.create_school(db, org.id, "Test School", "T1")
    names = set((await db.execute(select(OutboxEvent.name))).scalars())
    assert {"organisation.created", "school.created"} <= names
    assert school.org_id == org.id


async def test_schools_endpoint_stays_in_tenant_scope_and_paginates(
    client: httpx.AsyncClient,
) -> None:
    a = await make_org_setup()
    async with unit_of_work() as s:
        await make_school(s, a.org_id, "EA2")
    b = await make_org_setup()
    owner_a = await token_for(a.org_id, await make_member(a, "school_admin"))
    headers = bearer(owner_a)
    r1 = await client.get("/api/v1/platform/schools", params={"limit": 2}, headers=headers)
    assert r1.status_code == 200, r1.text
    page1 = r1.json()
    assert len(page1["items"]) == 2
    assert page1["next_cursor"]
    r2 = await client.get(
        "/api/v1/platform/schools",
        params={"limit": 2, "cursor": page1["next_cursor"]},
        headers=headers,
    )
    page2 = r2.json()
    assert len(page2["items"]) == 1
    assert page2["next_cursor"] is None
    codes = {s["code"] for s in page1["items"] + page2["items"]}
    assert codes == {"J1", "A1", "EA2"}

    owner_b = await token_for(b.org_id, await make_member(b, "school_admin"))
    rb = await client.get("/api/v1/platform/schools", headers=bearer(owner_b))
    assert {s["code"] for s in rb.json()["items"]} == {"J1", "A1"}
    assert not {s["id"] for s in rb.json()["items"]} & {s["id"] for s in page1["items"]}

    # A Jaipur-only admin sees Jaipur and nothing else.
    jaipur = await token_for(a.org_id, await make_member(a, "school_admin", "schools", [a.jaipur]))
    rj = await client.get("/api/v1/platform/schools", headers=bearer(jaipur))
    assert [s["code"] for s in rj.json()["items"]] == ["J1"]

    # A guardian holds no school-reading permission.
    guardian = await token_for(a.org_id, await make_member(a, "guardian", "self"))
    rg = await client.get("/api/v1/platform/schools", headers=bearer(guardian))
    assert rg.status_code == 403
    assert rg.json()["error"]["code"] == "access.denied"

    bad = await client.get("/api/v1/platform/schools", params={"cursor": "%%%"}, headers=headers)
    assert bad.status_code == 422
