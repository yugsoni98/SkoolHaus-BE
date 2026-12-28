from fastapi import APIRouter, Query

from app.core.http.deps import TenantDB
from app.core.http.pagination import Page, page_from_rows, paginate
from app.modules.access.actor import CurrentActor, require
from app.modules.platform.models import School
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
