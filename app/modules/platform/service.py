"""Platform rules. Writes go through here so events are always emitted with the change."""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.events.outbox import emit
from app.core.modules.models import SchoolModule
from app.core.modules.registry import ModuleRegistry
from app.modules.platform.models import Organisation, School, TenantRoute


async def create_organisation(
    session: AsyncSession, name: str, kind: str = "single_school"
) -> Organisation:
    org = Organisation(id=uuid7(), name={"en": name}, kind=kind)
    await apply_tenant(session, org.id)  # RLS on organisation is on its own id
    session.add(org)
    session.add(TenantRoute(org_id=org.id, database_key="shared"))
    await session.flush()
    await emit(session, "organisation.created", {"org_id": str(org.id)}, org_id=org.id)
    return org


async def create_school(
    session: AsyncSession, org_id: uuid.UUID, name: str, code: str, udise_code: str | None = None
) -> School:
    await apply_tenant(session, org_id)
    with tenant_scope(TenantContext(org_id=org_id)):
        school = School(
            id=uuid7(), org_id=org_id, name={"en": name}, code=code, udise_code=udise_code
        )
        session.add(school)
        await session.flush()
        await emit(session, "school.created", {"school_id": str(school.id)})
    return school


async def enable_module(
    session: AsyncSession,
    registry: ModuleRegistry,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    module_key: str,
) -> SchoolModule:
    if module_key not in registry.by_key:
        raise ValueError(f"unknown module {module_key!r}")
    await apply_tenant(session, org_id)
    with tenant_scope(TenantContext(org_id=org_id)):
        row = SchoolModule(
            org_id=org_id,
            school_id=school_id,
            module_key=module_key,
            enabled=True,
            enabled_at=datetime.now(UTC),
        )
        session.add(row)
        await session.flush()
        await emit(
            session, "module.enabled", {"school_id": str(school_id), "module_key": module_key}
        )
    return row
