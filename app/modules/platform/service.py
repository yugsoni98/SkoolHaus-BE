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


async def sync_lists(session: AsyncSession) -> None:
    """Upsert the shared lists from app.modules.platform.lists."""
    from sqlalchemy.dialects.postgresql import insert

    from app.modules.platform.lists import BOARD_RULES, GRADE_LEVELS, LANGUAGES
    from app.modules.platform.models import BoardRule, GradeLevel, Language

    for code, native, english, indian in LANGUAGES:
        stmt = insert(Language).values(
            code=code, native_name=native, english_name=english, indian=indian
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[Language.code],
                set_={"native_name": native, "english_name": english, "indian": indian},
            )
        )
    for code, position, stage, name in GRADE_LEVELS:
        stmt = insert(GradeLevel).values(
            code=code, position=position, stage=stage, default_name=name
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[GradeLevel.code],
                set_={"position": position, "stage": stage, "default_name": name},
            )
        )
    for r in BOARD_RULES:
        values = {
            "board": r.board,
            "grades": list(r.grades),
            "kind": r.kind,
            "params": r.params,
            "description": r.description,
        }
        stmt = insert(BoardRule).values(key=r.key, **values)
        await session.execute(
            stmt.on_conflict_do_update(index_elements=[BoardRule.key], set_=values)
        )


async def update_school(
    session: AsyncSession, school: School, changes: dict[str, object], actor_id: uuid.UUID | None
) -> dict[str, object]:
    """Apply validated profile changes; returns the before and after of each field."""
    from app.modules.audit.writer import audit

    diff: dict[str, object] = {}
    for field, value in changes.items():
        before = getattr(school, field)
        if before != value:
            diff[field] = {"before": before, "after": value}
            setattr(school, field, value)
    if diff:
        school.updated_by = actor_id
        await session.flush()
        await emit(session, "school.changed", {"school_id": str(school.id), "fields": sorted(diff)})
        await audit(
            session,
            "platform.school.changed",
            target_type="school",
            target_id=school.id,
            changes=diff,
        )
    return diff


async def set_module(
    session: AsyncSession,
    registry: ModuleRegistry,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    module_key: str,
    enabled: bool,
) -> SchoolModule:
    """Switch a switchable module on or off for one school. Core modules are always on."""
    from sqlalchemy import select

    from app.core.http.errors import Conflict, NotFound

    manifest = registry.by_key.get(module_key)
    if manifest is None:
        raise NotFound(code="module.unknown")
    if manifest.kind != "switchable":
        raise Conflict("Core modules are always on", code="module.core")
    await apply_tenant(session, org_id)
    with tenant_scope(TenantContext(org_id=org_id)):
        row = (
            await session.execute(
                select(SchoolModule).where(
                    SchoolModule.school_id == school_id, SchoolModule.module_key == module_key
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = SchoolModule(
                org_id=org_id, school_id=school_id, module_key=module_key, enabled=enabled
            )
            session.add(row)
        row.enabled = enabled
        if enabled:
            row.enabled_at = datetime.now(UTC)
        await session.flush()
        await emit(
            session,
            "module.enabled" if enabled else "module.disabled",
            {"school_id": str(school_id), "module_key": module_key},
        )
    return row
