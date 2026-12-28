"""Test helpers that create tenants the way the platform does: inside their own context."""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.tenant import apply_tenant


async def make_org(db: AsyncSession, name: str = "Org") -> uuid.UUID:
    org_id = uuid7()
    await apply_tenant(db, org_id)
    await db.execute(
        text(
            "INSERT INTO organisation (id, name, kind, status, default_language, timezone) "
            "VALUES (:id, CAST(:name AS jsonb), 'trust', 'active', 'en', 'Asia/Kolkata')"
        ),
        {"id": org_id, "name": f'{{"en": "{name}"}}'},
    )
    await db.execute(
        text("INSERT INTO tenant_route (org_id, database_key) VALUES (:id, 'shared')"),
        {"id": org_id},
    )
    return org_id


async def make_school(db: AsyncSession, org_id: uuid.UUID, code: str) -> uuid.UUID:
    school_id = uuid7()
    await apply_tenant(db, org_id)
    await db.execute(
        text(
            "INSERT INTO school (id, org_id, name, code, status) "
            "VALUES (:id, :org, CAST(:name AS jsonb), :code, 'active')"
        ),
        {"id": school_id, "org": org_id, "name": f'{{"en": "School {code}"}}', "code": code},
    )
    return school_id
