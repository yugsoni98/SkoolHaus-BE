"""Write the loaded manifests into the module table, and read a school's switches."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.modules.models import Module, SchoolModule
from app.core.modules.registry import ModuleRegistry


async def sync_catalogue(session: AsyncSession, registry: ModuleRegistry) -> None:
    for m in registry.manifests:
        stmt = insert(Module).values(key=m.key, version=m.version, kind=m.kind, name=m.name)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Module.key],
            set_={"version": m.version, "kind": m.kind, "name": m.name, "synced_at": func.now()},
        )
        await session.execute(stmt)


async def enabled_for_school(
    session: AsyncSession, registry: ModuleRegistry, school_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(SchoolModule.module_key, SchoolModule.enabled).where(
                SchoolModule.school_id == school_id
            )
        )
    ).all()
    switched = {key: on for key, on in rows}
    out = []
    for m in registry.manifests:
        on = m.kind == "core" or switched.get(m.key, False)
        if on:
            out.append({"key": m.key, "name": m.name, "version": m.version, "kind": m.kind})
    return out
