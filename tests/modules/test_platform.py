import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events.models import OutboxEvent
from app.modules.platform import service
from tests.factories import make_org, make_school


async def test_create_org_and_school_emit_events(db: AsyncSession) -> None:
    org = await service.create_organisation(db, "Test Trust", "trust")
    school = await service.create_school(db, org.id, "Test School", "T1")
    names = set((await db.execute(select(OutboxEvent.name))).scalars())
    assert {"organisation.created", "school.created"} <= names
    assert school.org_id == org.id


async def test_schools_endpoint_stays_in_tenant_and_paginates(
    client: httpx.AsyncClient,
) -> None:
    from app.core.db.session import unit_of_work

    async with unit_of_work() as s:
        a = await make_org(s, "Endpoint A")
        for i in range(3):
            await make_school(s, a, f"EA{i}")
        b = await make_org(s, "Endpoint B")
        await make_school(s, b, "EB0")
    try:
        headers = {"X-Dev-Org-Id": str(a)}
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
        assert codes == {"EA0", "EA1", "EA2"}

        rb = await client.get("/api/v1/platform/schools", headers={"X-Dev-Org-Id": str(b)})
        assert {s["code"] for s in rb.json()["items"]} == {"EB0"}

        bad = await client.get(
            "/api/v1/platform/schools", params={"cursor": "%%%"}, headers=headers
        )
        assert bad.status_code == 422
    finally:
        from sqlalchemy import text

        from app.core.db.tenant import apply_tenant

        async with unit_of_work() as s:
            for org in (a, b):
                await apply_tenant(s, org)
                await s.execute(text("DELETE FROM school"))
                await s.execute(text("DELETE FROM organisation"))
