import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, NotFound
from app.core.http.pagination import Page, page_from_rows, paginate
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require, self_only
from app.modules.audit.writer import audit
from app.modules.platform import service
from app.modules.platform.lists import STATES
from app.modules.platform.models import Language, Organisation, School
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
        query = query.where(School.id.in_(scope.schools))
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


def _school_detail(s: School) -> SchoolDetailOut:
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
        custom=s.custom,
        status=s.status,
    )


async def _school_in_scope(db: TenantDB, actor: Actor, school_id: uuid.UUID, code: str) -> School:
    school = await db.get(School, school_id)
    if school is None or not actor.scope_for(code).covers_school(school.id):
        raise NotFound(code="platform.school_not_found")
    return school


@router.get(
    "/schools/{school_id}",
    response_model=SchoolDetailOut,
    dependencies=[require("platform.school.read")],
)
async def get_school(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> SchoolDetailOut:
    return _school_detail(await _school_in_scope(db, actor, school_id, "platform.school.read"))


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
    await service.update_school(db, school, changes, actor.account_id)
    return _school_detail(school)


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
    return _school_detail(school)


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
