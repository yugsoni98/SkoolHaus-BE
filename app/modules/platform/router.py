from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.http.pagination import Page, page_from_rows, paginate
from app.modules.access.actor import CurrentActor, not_during_support, require
from app.modules.audit.writer import audit
from app.modules.platform.models import Organisation, School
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
