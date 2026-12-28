"""Row-level security must hold even when application code forgets its own filter."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.engine import get_engine
from app.core.db.ids import uuid7
from app.core.db.tenant import NoTenantContext, TenantContext, apply_tenant, tenant_scope
from app.modules.platform.models import School
from app.modules.platform.repository import SchoolRepository
from tests.factories import make_org, make_school


@pytest.fixture
async def two_orgs(db: AsyncSession) -> dict[str, object]:
    a = await make_org(db, "Org A")
    a1 = await make_school(db, a, "A1")
    a2 = await make_school(db, a, "A2")
    b = await make_org(db, "Org B")
    b1 = await make_school(db, b, "B1")
    return {"a": a, "a1": a1, "a2": a2, "b": b, "b1": b1}


async def _count(db: AsyncSession, sql: str) -> int:
    return int((await db.execute(text(sql))).scalar_one())


async def test_unfiltered_query_sees_only_own_tenant(db: AsyncSession, two_orgs: dict) -> None:
    await apply_tenant(db, two_orgs["a"])
    assert await _count(db, "SELECT count(*) FROM school") == 2
    assert await _count(db, "SELECT count(*) FROM organisation") == 1
    await apply_tenant(db, two_orgs["b"])
    assert await _count(db, "SELECT count(*) FROM school") == 1


async def test_no_tenant_sees_nothing(db: AsyncSession, two_orgs: dict) -> None:
    await apply_tenant(db, None)
    assert await _count(db, "SELECT count(*) FROM school") == 0
    assert await _count(db, "SELECT count(*) FROM organisation") == 0


async def test_cross_tenant_update_and_delete_touch_nothing(
    db: AsyncSession, two_orgs: dict
) -> None:
    await apply_tenant(db, two_orgs["a"])
    upd = await db.execute(
        text("UPDATE school SET status = 'hacked' WHERE id = :id"), {"id": two_orgs["b1"]}
    )
    dele = await db.execute(text("DELETE FROM school WHERE id = :id"), {"id": two_orgs["b1"]})
    assert upd.rowcount == 0  # type: ignore[attr-defined]
    assert dele.rowcount == 0  # type: ignore[attr-defined]
    await apply_tenant(db, two_orgs["b"])
    status = (await db.execute(text("SELECT status FROM school"))).scalar_one()
    assert status == "active"


async def test_cross_tenant_insert_is_refused(db: AsyncSession, two_orgs: dict) -> None:
    await apply_tenant(db, two_orgs["a"])
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.begin_nested():
            await db.execute(
                text(
                    "INSERT INTO school (id, org_id, name, code, status) "
                    "VALUES (:id, :org, '{}'::jsonb, 'X1', 'active')"
                ),
                {"id": uuid7(), "org": two_orgs["b"]},
            )


async def test_moving_a_row_to_another_tenant_is_refused(db: AsyncSession, two_orgs: dict) -> None:
    await apply_tenant(db, two_orgs["a"])
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.begin_nested():
            await db.execute(
                text("UPDATE school SET org_id = :b WHERE id = :id"),
                {"b": two_orgs["b"], "id": two_orgs["a1"]},
            )


async def test_tenant_setting_does_not_leak_to_next_transaction() -> None:
    async with get_engine().connect() as conn:
        async with conn.begin():
            await conn.execute(
                text("SELECT set_config('app.org_id', :o, true)"), {"o": str(uuid7())}
            )
        async with conn.begin():
            value = (
                await conn.execute(text("SELECT current_setting('app.org_id', true)"))
            ).scalar_one()
    assert value in (None, "")


async def test_repository_filters_by_context(db: AsyncSession, two_orgs: dict) -> None:
    await apply_tenant(db, None)  # even with no DB tenant, the code filter applies on its own
    await apply_tenant(db, two_orgs["a"])
    with tenant_scope(TenantContext(org_id=two_orgs["a"])):
        schools = await SchoolRepository(db).list()
    assert {s.code for s in schools} == {"A1", "A2"}


async def test_repository_add_sets_tenant(db: AsyncSession, two_orgs: dict) -> None:
    await apply_tenant(db, two_orgs["b"])
    with tenant_scope(TenantContext(org_id=two_orgs["b"])):
        s = await SchoolRepository(db).add(School(name={"en": "New"}, code="B2", org_id=uuid7()))
    assert s.org_id == two_orgs["b"]


async def test_repository_without_context_raises(db: AsyncSession) -> None:
    with pytest.raises(NoTenantContext):
        await SchoolRepository(db).list()
