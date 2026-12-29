import uuid
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.http.pagination import Page, page_from_rows, paginate
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require, self_only
from app.modules.audit.writer import audit
from app.modules.platform import custom_fields, logo, service, settings_store
from app.modules.platform.lists import STATES
from app.modules.platform.models import CustomFieldDefinition, Language, Organisation, School
from app.modules.platform.profile import Branding, SchoolDetailOut, SchoolPatch, translatable
from app.modules.platform.repository import SchoolRepository
from app.modules.platform.schemas import SchoolOut

router = APIRouter()


@router.get(
    "/schools", response_model=Page[SchoolOut], dependencies=[require("platform.school.read")]
)
async def list_schools(
    actor: CurrentActor,
    db: TenantDB,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> Page[SchoolOut]:
    query = SchoolRepository(db).query()
    scope = actor.scope_for("platform.school.read")
    if not scope.org:
        # A class or subject teacher sees the schools of the sections they teach
        query = query.where(School.id.in_(scope.schools | scope.section_schools))
    stmt = paginate(query, School.id, cursor, limit)
    rows = list((await db.execute(stmt)).scalars().all())
    rows, next_cursor = page_from_rows(rows, limit, lambda s: s.id)
    return Page[SchoolOut](
        items=[SchoolOut.model_validate(r) for r in rows], next_cursor=next_cursor
    )


class OrganisationSettingsIn(BaseModel):
    allow_support_access: bool


class OrganisationSettingsOut(BaseModel):
    allow_support_access: bool


@router.patch(
    "/organisation",
    response_model=OrganisationSettingsOut,
    dependencies=[require("platform.organisation.manage")],
)
async def update_organisation(
    body: OrganisationSettingsIn, actor: CurrentActor, db: TenantDB
) -> OrganisationSettingsOut:
    not_during_support(actor)
    org = await db.get(Organisation, actor.org_id)
    if org is None:
        raise NotFound()
    before = org.allow_support_access
    org.allow_support_access = body.allow_support_access
    await db.flush()
    await audit(
        db,
        "platform.organisation.support_access_changed",
        target_type="organisation",
        target_id=org.id,
        changes={"before": before, "after": org.allow_support_access},
    )
    return OrganisationSettingsOut(allow_support_access=org.allow_support_access)


def _school_detail(s: School, custom: dict[str, object] | None = None) -> SchoolDetailOut:
    branding = Branding.model_validate(s.branding).with_text_colours() if s.branding else {}
    return SchoolDetailOut(
        id=s.id,
        name=s.name,
        short_name=s.short_name or {},
        code=s.code,
        udise_code=s.udise_code,
        board_affiliations=s.board_affiliations,
        address=s.address,
        medium=s.medium,
        timezone=s.timezone,
        working_days=s.working_days,
        saturdays_off=s.saturdays_off,
        branding=branding,
        custom=custom if custom is not None else {},
        status=s.status,
    )


async def _school_in_scope(db: TenantDB, actor: Actor, school_id: uuid.UUID, code: str) -> School:
    school = await db.get(School, school_id)
    scope = actor.scope_for(code)
    # Reading a school's profile is open to anyone who works in part of it; changing it is not
    allowed = scope.touches_school if code == "platform.school.read" else scope.covers_school
    if school is None or not allowed(school.id):
        raise NotFound(code="platform.school_not_found")
    return school


@router.get(
    "/schools/{school_id}",
    response_model=SchoolDetailOut,
    dependencies=[require("platform.school.read")],
)
async def get_school(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> SchoolDetailOut:
    school = await _school_in_scope(db, actor, school_id, "platform.school.read")
    return await _detail_for(db, actor, school)


async def _detail_for(db: TenantDB, actor: Actor, school: School) -> SchoolDetailOut:
    defs = await custom_fields.definitions(db, "school")
    return _school_detail(school, custom_fields.visible(defs, school.custom or {}, actor.has))


@router.patch(
    "/schools/{school_id}",
    response_model=SchoolDetailOut,
    dependencies=[require("platform.school.manage")],
)
async def patch_school(
    school_id: uuid.UUID, body: SchoolPatch, actor: CurrentActor, db: TenantDB
) -> SchoolDetailOut:
    not_during_support(actor)
    school = await _school_in_scope(db, actor, school_id, "platform.school.manage")
    changes = body.model_dump(exclude_unset=True, mode="json", exclude={"custom"})
    if "branding" in changes:
        # The logo files are set only by the logo upload, never by a patch
        kept = {k: (school.branding or {}).get(k) for k in ("logo_key", "icon_key")}
        changes["branding"] = {**(changes["branding"] or {}), **kept}
    if body.custom is not None:
        defs = await custom_fields.definitions(db, "school")
        changes["custom"] = custom_fields.validate_values(defs, body.custom, school.custom or {})
    await service.update_school(db, school, changes, actor.account_id)
    return await _detail_for(db, actor, school)


@router.put(
    "/schools/{school_id}/logo",
    response_model=SchoolDetailOut,
    dependencies=[require("platform.school.manage")],
)
async def put_school_logo(
    school_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> SchoolDetailOut:
    """The logo is the raw request body: a PNG or JPEG of up to 1 MB."""
    not_during_support(actor)
    school = await _school_in_scope(db, actor, school_id, "platform.school.manage")
    declared = int(request.headers.get("content-length") or 0)
    if declared > logo.MAX_BYTES:
        raise ValidationFailed("The logo can be up to 1 MB", code="file.too_large")
    data, size = bytearray(), 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > logo.MAX_BYTES:
            raise ValidationFailed("The logo can be up to 1 MB", code="file.too_large")
        data += chunk
    before = (school.branding or {}).get("logo_key")
    row = await logo.save_logo(db, school, bytes(data), actor.account_id)
    await audit(
        db,
        "platform.school.logo_changed",
        target_type="school",
        target_id=school.id,
        changes={"before": before, "after": str(row.id)},
    )
    return await _detail_for(db, actor, school)


@router.delete(
    "/schools/{school_id}/logo",
    response_model=SchoolDetailOut,
    dependencies=[require("platform.school.manage")],
)
async def delete_school_logo(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> SchoolDetailOut:
    not_during_support(actor)
    school = await _school_in_scope(db, actor, school_id, "platform.school.manage")
    branding = dict(school.branding or {})
    before = branding.pop("logo_key", None)
    if before:
        school.branding = branding
        school.updated_by = actor.account_id
        await db.flush()
        await audit(
            db,
            "platform.school.logo_changed",
            target_type="school",
            target_id=school.id,
            changes={"before": before, "after": None},
        )
    return await _detail_for(db, actor, school)


class NewSchoolIn(BaseModel):
    name: dict[str, str]
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


@router.post(
    "/schools",
    response_model=SchoolDetailOut,
    status_code=201,
    dependencies=[require("platform.organisation.manage")],
)
async def create_school(body: NewSchoolIn, actor: CurrentActor, db: TenantDB) -> SchoolDetailOut:
    not_during_support(actor)
    exists = (await db.execute(select(School.id).where(School.code == body.code))).first()
    if exists:
        raise Conflict("A school with this code already exists", code="platform.school_code_taken")
    school = await service.create_school(db, actor.org_id, body.name["en"], body.code)
    school.name = body.name
    await db.flush()
    await audit(
        db,
        "platform.school.created",
        target_type="school",
        target_id=school.id,
        changes={"name": body.name, "code": body.code},
    )
    return await _detail_for(db, actor, school)


class LanguageOut(BaseModel):
    code: str
    native_name: str
    english_name: str
    indian: bool


@router.get("/languages", response_model=list[LanguageOut], dependencies=[self_only()])
async def languages(db: TenantDB) -> list[LanguageOut]:
    rows = (await db.execute(select(Language).order_by(Language.english_name))).scalars()
    return [
        LanguageOut(
            code=r.code, native_name=r.native_name, english_name=r.english_name, indian=r.indian
        )
        for r in rows
    ]


@router.get("/states", dependencies=[self_only()])
async def states() -> dict[str, list[str]]:
    return {"items": list(STATES)}


def _require_level(actor: Actor, code: str, school_id: uuid.UUID | None) -> None:
    scope = actor.scope_for(code)
    if school_id is None and not scope.org:
        raise Forbidden(
            "Organisation settings need organisation-wide access", code="access.scope_too_wide"
        )
    if school_id is not None and not scope.covers_school(school_id):
        raise NotFound(code="platform.school_not_found")


@router.get("/settings", dependencies=[require("platform.setting.read")])
async def get_settings(
    request: Request, actor: CurrentActor, db: TenantDB, school_id: uuid.UUID | None = None
) -> dict[str, object]:
    _require_level(actor, "platform.setting.read", school_id)
    return {
        "school_id": str(school_id) if school_id else None,
        "modules": await settings_store.resolved(
            db, request.app.state.registry, actor.org_id, school_id
        ),
    }


class SettingIn(BaseModel):
    module: str = Field(max_length=32)
    key: str = Field(max_length=64)
    value: Any = None
    school_id: uuid.UUID | None = None


@router.put("/settings", dependencies=[require("platform.setting.manage")])
async def put_setting(
    body: SettingIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    _require_level(actor, "platform.setting.manage", body.school_id)
    stored = await settings_store.write(
        db,
        request.app.state.registry,
        actor.org_id,
        body.school_id,
        body.module,
        body.key,
        body.value,
        actor.account_id,
    )
    return {
        "module": body.module,
        "key": body.key,
        "value": stored,
        "school_id": str(body.school_id) if body.school_id else None,
    }


@router.get("/custom-fields", dependencies=[require("platform.custom_field.read")])
async def list_custom_fields(
    db: TenantDB, entity: str | None = None, include_retired: bool = False
) -> dict[str, list[object]]:
    stmt = select(CustomFieldDefinition).order_by(
        CustomFieldDefinition.entity, CustomFieldDefinition.position
    )
    if entity:
        stmt = stmt.where(CustomFieldDefinition.entity == entity)
    if not include_retired:
        stmt = stmt.where(CustomFieldDefinition.status == "active")
    rows = (await db.execute(stmt)).scalars()
    return {"items": [custom_fields.definition_out(d) for d in rows]}


def _org_wide(actor: Actor) -> None:
    if not actor.scope_for("platform.custom_field.manage").org:
        raise Forbidden(
            "Custom fields apply to the whole organisation", code="access.scope_too_wide"
        )


@router.post(
    "/custom-fields", status_code=201, dependencies=[require("platform.custom_field.manage")]
)
async def create_custom_field(
    body: custom_fields.DefinitionIn, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    _org_wide(actor)
    exists = (
        await db.execute(
            select(CustomFieldDefinition.id).where(
                CustomFieldDefinition.entity == body.entity, CustomFieldDefinition.key == body.key
            )
        )
    ).first()
    if exists:
        raise Conflict("A field with this key exists", code="custom_field.key_taken")
    if body.read_permission and not actor.has(body.read_permission):
        raise Forbidden(
            "You can only use a permission you hold", details={"missing": [body.read_permission]}
        )
    d = CustomFieldDefinition(
        id=custom_fields.new_id(),
        org_id=actor.org_id,
        created_by=actor.account_id,
        **body.model_dump(mode="json"),
    )
    db.add(d)
    await db.flush()
    await audit(
        db,
        "platform.custom_field.created",
        target_type="custom_field",
        target_id=d.id,
        changes=body.model_dump(mode="json"),
    )
    return custom_fields.definition_out(d)


class CustomFieldPatch(BaseModel):
    label: dict[str, str] | None = None
    required: bool | None = None
    rules: custom_fields.Rules | None = None
    position: int | None = None

    @field_validator("label")
    @classmethod
    def _label(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


@router.patch("/custom-fields/{field_id}", dependencies=[require("platform.custom_field.manage")])
async def patch_custom_field(
    field_id: uuid.UUID, body: CustomFieldPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    _org_wide(actor)
    d = await db.get(CustomFieldDefinition, field_id)
    if d is None or d.status != "active":
        raise NotFound(code="custom_field.not_found")
    changes = body.model_dump(exclude_unset=True, mode="json")
    merged = custom_fields.DefinitionIn.model_validate(
        {**custom_fields.definition_out(d), **changes}
    )  # the shape rules still hold
    for k in changes:
        setattr(d, k, getattr(merged, k) if k != "rules" else merged.rules.model_dump())
    d.label = merged.label
    d.updated_by = actor.account_id
    await db.flush()
    await audit(
        db,
        "platform.custom_field.changed",
        target_type="custom_field",
        target_id=d.id,
        changes=changes,
    )
    return custom_fields.definition_out(d)


@router.delete("/custom-fields/{field_id}", dependencies=[require("platform.custom_field.manage")])
async def retire_custom_field(
    field_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    """Hides the field; stored values stay for the audit trail."""
    not_during_support(actor)
    _org_wide(actor)
    d = await db.get(CustomFieldDefinition, field_id)
    if d is None or d.status != "active":
        raise NotFound(code="custom_field.not_found")
    d.status = "retired"
    await db.flush()
    await audit(
        db,
        "platform.custom_field.retired",
        target_type="custom_field",
        target_id=d.id,
        changes={"key": d.key, "entity": d.entity},
    )
    return custom_fields.definition_out(d)


class ModuleSwitch(BaseModel):
    enabled: bool


@router.put(
    "/schools/{school_id}/modules/{module_key}", dependencies=[require("platform.module.manage")]
)
async def switch_module(
    school_id: uuid.UUID,
    module_key: str,
    body: ModuleSwitch,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, Any]:
    """Turn a switchable module on or off for one school. Core modules are always on."""
    from datetime import UTC, datetime

    from app.core.modules.models import SchoolModule

    not_during_support(actor)
    if not actor.scope_for("platform.module.manage").covers_school(school_id):
        raise NotFound(code="record.not_found")
    manifest = request.app.state.registry.by_key.get(module_key)
    if manifest is None:
        raise NotFound(code="module.unknown")
    if manifest.kind != "switchable":
        raise Conflict("Core modules are always on", code="module.core")
    row = (
        await db.execute(
            select(SchoolModule).where(
                SchoolModule.school_id == school_id, SchoolModule.module_key == module_key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = SchoolModule(
            org_id=actor.org_id, school_id=school_id, module_key=module_key, enabled=body.enabled
        )
        db.add(row)
    row.enabled = body.enabled
    row.enabled_at = datetime.now(UTC) if body.enabled else row.enabled_at
    await db.flush()
    await audit(
        db,
        f"platform.module.{'enabled' if body.enabled else 'disabled'}",
        target_type="school",
        target_id=school_id,
        changes={"module": module_key},
    )
    return {"school_id": str(school_id), "module": module_key, "enabled": row.enabled}
