"""/api/v1/me/teaching: what the signed-in teacher teaches today."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.modules.academic import teaching
from app.modules.academic.models import (
    AcademicYear,
    SchoolClass,
    Section,
    Subject,
    TeachingAssignment,
)
from app.modules.access.actor import CurrentActor, self_only

router = APIRouter()


@router.get("/teaching", dependencies=[self_only()])
async def my_teaching(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    rows = await db.execute(
        select(TeachingAssignment, Section, SchoolClass, Subject)
        .join(Section, Section.id == TeachingAssignment.section_id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .join(AcademicYear, AcademicYear.id == TeachingAssignment.year_id)
        .outerjoin(Subject, Subject.id == TeachingAssignment.subject_id)
        .where(TeachingAssignment.account_id == actor.account_id, AcademicYear.status == "active")
        .order_by(SchoolClass.position, Section.name)
    )
    items = []
    for a, sec, cls, subj in rows.all():
        out = teaching.out(a)
        if not out["current"]:
            continue
        items.append(
            {
                **out,
                "school_id": str(sec.school_id),
                "class": cls.name,
                "section": sec.display_name,
                "subject": subj.name if subj else None,
            }
        )
    return {"items": items}
