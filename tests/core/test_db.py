import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.base import NAMING_CONVENTION, Base
from app.core.db.ids import uuid7


def test_uuid7_is_time_ordered_and_versioned() -> None:
    ids = [uuid7() for _ in range(50)]
    assert all(isinstance(i, uuid.UUID) and i.version == 7 for i in ids)
    assert ids == sorted(ids)


def test_naming_convention_set_on_metadata() -> None:
    assert Base.metadata.naming_convention["pk"] == NAMING_CONVENTION["pk"]


async def test_app_role_cannot_bypass_rls_or_run_ddl(db: AsyncSession) -> None:
    row = (
        await db.execute(
            text("SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert row == ("classhive_app", False)


async def test_app_role_cannot_create_tables(db: AsyncSession) -> None:
    import pytest
    from sqlalchemy.exc import ProgrammingError

    with pytest.raises(ProgrammingError):
        async with db.begin_nested():
            await db.execute(text("CREATE TABLE should_fail (id int)"))
