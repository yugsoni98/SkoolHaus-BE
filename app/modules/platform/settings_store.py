"""Module settings: school value, then organisation value, then the manifest default.

Each module declares a pydantic settings model in its manifest. A write is checked by
validating the whole model with the new value in place, so cross-field rules hold too.
"""

import json
import uuid
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound, ValidationFailed
from app.core.modules.registry import ModuleRegistry
from app.core.redis import get_redis
from app.modules.platform.models import SettingValue

CACHE_TTL = 600


def _schema(registry: ModuleRegistry, module_key: str) -> type[BaseModel]:
    m = registry.by_key.get(module_key)
    if m is None or m.settings_schema is None:
        raise NotFound("This module has no settings", code="settings.module_unknown")
    return m.settings_schema


async def _version(org_id: uuid.UUID) -> int:
    raw = await get_redis().get(f"settings_ver:{org_id}")
    return int(raw or 0)


async def _rows(db: AsyncSession, school_id: uuid.UUID | None) -> list[SettingValue]:
    stmt = select(SettingValue).where(
        (SettingValue.school_id.is_(None)) | (SettingValue.school_id == school_id)
    )
    return list((await db.execute(stmt)).scalars())


async def resolved(
    db: AsyncSession, registry: ModuleRegistry, org_id: uuid.UUID, school_id: uuid.UUID | None
) -> dict[str, dict[str, dict[str, Any]]]:
    """{module: {key: {"value": v, "source": "school" | "organisation" | "default"}}}"""
    r = get_redis()
    cache_key = f"settings:{org_id}:{school_id}:{await _version(org_id)}"
    cached = await r.get(cache_key)
    if cached:
        data: dict[str, dict[str, dict[str, Any]]] = json.loads(cached)
        return data
    rows = await _rows(db, school_id)
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for m in registry.manifests:
        if m.settings_schema is None:
            continue
        defaults = m.settings_schema().model_dump(mode="json")
        values = {k: {"value": v, "source": "default"} for k, v in defaults.items()}
        for level in ("organisation", "school"):
            for row in rows:
                if row.module_key != m.key or row.key not in values:
                    continue
                if (level == "school") == (row.school_id is not None):
                    values[row.key] = {"value": row.value, "source": level}
        out[m.key] = values
    await r.set(cache_key, json.dumps(out), ex=CACHE_TTL)
    return out


async def read(
    db: AsyncSession,
    registry: ModuleRegistry,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    module_key: str,
) -> Any:
    """The module's settings model, filled from the layers."""
    schema = _schema(registry, module_key)
    layers = (await resolved(db, registry, org_id, school_id)).get(module_key, {})
    return schema.model_validate({k: v["value"] for k, v in layers.items()})


async def write(
    db: AsyncSession,
    registry: ModuleRegistry,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    module_key: str,
    key: str,
    value: Any,
    actor_id: uuid.UUID | None,
) -> Any:
    """Set (or with value None, clear) one setting at one level. Returns the stored value."""
    from app.core.db.ids import uuid7
    from app.modules.audit.writer import audit

    schema = _schema(registry, module_key)
    if key not in schema.model_fields:
        raise ValidationFailed("Unknown setting", code="settings.key_unknown", details={"key": key})
    current = await read(db, registry, org_id, school_id, module_key)
    candidate = current.model_dump(mode="json")
    if value is not None:
        candidate[key] = value
    try:
        checked = schema.model_validate(candidate)
    except ValidationError as exc:
        raise ValidationFailed(
            "That value isn't allowed",
            code="settings.value_invalid",
            details={"key": key, "errors": [e["msg"] for e in exc.errors(include_url=False)]},
        ) from exc
    row = (
        await db.execute(
            select(SettingValue).where(
                SettingValue.module_key == module_key,
                SettingValue.key == key,
                SettingValue.school_id.is_(None)
                if school_id is None
                else SettingValue.school_id == school_id,
            )
        )
    ).scalar_one_or_none()
    before = row.value if row else None
    stored = checked.model_dump(mode="json")[key] if value is not None else None
    if value is None:
        if row is not None:
            await db.delete(row)
    elif row is None:
        db.add(
            SettingValue(
                id=uuid7(),
                org_id=org_id,
                school_id=school_id,
                module_key=module_key,
                key=key,
                value=stored,
                created_by=actor_id,
            )
        )
    else:
        row.value = stored
        row.updated_by = actor_id
    await db.flush()
    await get_redis().incr(f"settings_ver:{org_id}")
    await audit(
        db,
        "platform.setting.changed",
        target_type="school" if school_id else "organisation",
        target_id=school_id or org_id,
        changes={"module": module_key, "key": key, "before": before, "after": stored},
    )
    return stored
