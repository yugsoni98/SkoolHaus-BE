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


def _messages(exc: ValidationError, changed: list[str]) -> dict[str, list[str]]:
    """Each error under the field it is about. A rule across fields (no field of its own)
    goes under the one changed field, or under "" when several changed."""
    out: dict[str, list[str]] = {}
    for e in exc.errors(include_url=False):
        msg = e["msg"].removeprefix("Value error, ")
        loc = str(e["loc"][0]) if e["loc"] else (changed[0] if len(changed) == 1 else "")
        out.setdefault(loc, []).append(msg)
    return out


async def _check_schools(
    db: AsyncSession,
    schema: type[BaseModel],
    module_key: str,
    org_values: dict[str, Any],
    defaults: dict[str, Any],
    values: dict[str, Any],
) -> None:
    """An organisation change must still work with each school's own values, else that
    school's settings couldn't be read at all (say a school keeps its hard limit at 35
    and the organisation raises the normal limit to 40)."""
    rows = (
        await db.execute(
            select(SettingValue).where(
                SettingValue.module_key == module_key, SettingValue.school_id.is_not(None)
            )
        )
    ).scalars()
    by_school: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        if row.key in defaults and row.school_id is not None:
            by_school.setdefault(row.school_id, {})[row.key] = row.value
    for school, own in by_school.items():
        try:
            schema.model_validate({**org_values, **own})
        except ValidationError as exc:
            from app.modules.platform.models import School

            place = await db.get(School, school)
            name = (place.name or {}).get("en") if place else None
            raise ValidationFailed(
                f"That clashes with {name or 'a school'}'s own setting. "
                "Change or clear the school's value first.",
                code="settings.clashes_with_school",
                details={"fields": _messages(exc, list(values)), "school_id": str(school)},
            ) from exc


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
    try:
        stored = await write_many(
            db, registry, org_id, school_id, module_key, {key: value}, actor_id
        )
    except ValidationFailed as exc:
        fields = (exc.details or {}).get("fields", {})
        if exc.code == "settings.value_invalid":
            exc.details = {
                "key": key,
                "errors": [m for msgs in fields.values() for m in msgs],
                "fields": fields,
            }
        raise
    return stored[key]


async def write_many(
    db: AsyncSession,
    registry: ModuleRegistry,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    module_key: str,
    values: dict[str, Any],
    actor_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Set (or with None, clear) several settings of one module at one level together.

    The whole model is checked once with every new value in place, so two fields that
    depend on each other can change in one go. Nothing is saved unless all pass. Each
    change is audited with its value at this level before and after.
    """
    from app.core.db.ids import uuid7
    from app.modules.audit.writer import audit

    schema = _schema(registry, module_key)
    unknown = [k for k in values if k not in schema.model_fields]
    if unknown:
        raise ValidationFailed(
            "Unknown setting",
            code="settings.key_unknown",
            details={"key": unknown[0], "fields": {k: ["Unknown setting"] for k in unknown}},
        )
    current = await read(db, registry, org_id, school_id, module_key)
    candidate = current.model_dump(mode="json")
    if school_id is not None:
        # A cleared school value falls back to the organisation's, so check with that one
        org_level = await read(db, registry, org_id, None, module_key)
        fallback = org_level.model_dump(mode="json")
    else:
        fallback = schema().model_dump(mode="json")
    for key, value in values.items():
        candidate[key] = fallback[key] if value is None else value
    try:
        checked = schema.model_validate(candidate).model_dump(mode="json")
    except ValidationError as exc:
        fields = _messages(exc, list(values))
        raise ValidationFailed(
            "That value isn't allowed",
            code="settings.value_invalid",
            details={"fields": fields},
        ) from exc
    if school_id is None:
        await _check_schools(db, schema, module_key, checked, fallback, values)
    rows = {
        r.key: r
        for r in (
            await db.execute(
                select(SettingValue).where(
                    SettingValue.module_key == module_key,
                    SettingValue.key.in_(list(values)),
                    SettingValue.school_id.is_(None)
                    if school_id is None
                    else SettingValue.school_id == school_id,
                )
            )
        ).scalars()
    }
    out: dict[str, Any] = {}
    for key, value in values.items():
        row = rows.get(key)
        before = row.value if row else None
        stored = checked[key] if value is not None else None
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
        out[key] = stored
        if before != stored:
            await audit(
                db,
                "platform.setting.changed",
                target_type="school" if school_id else "organisation",
                target_id=school_id or org_id,
                changes={"module": module_key, "key": key, "before": before, "after": stored},
            )
    await db.flush()
    await get_redis().incr(f"settings_ver:{org_id}")
    return out
