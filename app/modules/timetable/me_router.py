"""/api/v1/me/timetable: my week from the published timetable. A teacher sees their own
periods and the substitutions they cover; a pupil or parent sees each child's section."""

import uuid
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.modules.guard import module_on
from app.modules.access.actor import CurrentActor, self_only
from app.modules.attendance.sheet import today as ist_today
from app.modules.people.visibility import own_student_ids
from app.modules.timetable import service
from app.modules.timetable.models import Substitution

router = APIRouter()


async def teacher_week(db: TenantDB, account_id: uuid.UUID, today: date) -> dict[str, Any] | None:
    from app.modules.academic.models import AcademicYear, TeachingAssignment

    years = (
        (
            await db.execute(
                select(AcademicYear)
                .join(TeachingAssignment, TeachingAssignment.year_id == AcademicYear.id)
                .where(TeachingAssignment.account_id == account_id, AcademicYear.status == "active")
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    for y in years:
        if not await module_on(db, y.school_id, "timetable"):
            continue
        tt = await service.published(db, y.id)
        if tt is None:
            continue
        g = await service.grid(db, tt, teacher_id=account_id)
        monday = today - timedelta(days=today.weekday())
        covers = (
            await db.execute(
                select(Substitution).where(
                    Substitution.substitute_id == account_id,
                    Substitution.on_date >= monday,
                    Substitution.on_date < monday + timedelta(days=7),
                )
            )
        ).scalars()
        g["covering"] = [
            {"date": s.on_date.isoformat(), "period": s.period, "section_id": str(s.section_id)}
            for s in covers
        ]
        return g
    return None


@router.get("/timetable", dependencies=[self_only()])
async def my_timetable(actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    from app.modules.people.students import current_enrolment

    today = ist_today()
    out: dict[str, Any] = {"date": today.isoformat()}
    mine = await teacher_week(db, actor.account_id, today)
    if mine:
        out["teaching"] = mine
    kids = []
    for sid in (await db.execute(own_student_ids(actor))).scalars():
        e = await current_enrolment(db, sid)
        if e is None or not await module_on(db, e.school_id, "timetable"):
            continue
        tt = await service.published(db, e.year_id)
        if tt is not None:
            kids.append(
                {"student_id": str(sid), **await service.grid(db, tt, section_id=e.section_id)}
            )
    if kids:
        out["children"] = kids
    return out
