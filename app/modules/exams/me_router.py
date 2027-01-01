"""/api/v1/me/results and /me/hpc: a pupil's or parent's published results, report cards and
their own part of the holistic progress card."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.modules.guard import module_on
from app.modules.access.actor import CurrentActor, self_only
from app.modules.audit.writer import audit_download
from app.modules.exams import service
from app.modules.exams.models import AssessmentPlan, ExamResult
from app.modules.identity.models import UserAccount
from app.modules.people.models import Enrolment, Student
from app.modules.people.visibility import own_student_ids

router = APIRouter()


async def _mine(db: TenantDB, actor: Any) -> list[uuid.UUID]:
    return list((await db.execute(own_student_ids(actor))).scalars())


@router.get("/results", dependencies=[self_only()])
async def my_results(actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    out = []
    for sid in await _mine(db, actor):
        st = await db.get(Student, sid)
        if st is None or not await module_on(db, st.school_id, "exams"):
            continue
        rows = (
            await db.execute(
                select(ExamResult, AssessmentPlan)
                .join(AssessmentPlan, AssessmentPlan.id == ExamResult.plan_id)
                .where(ExamResult.student_id == sid, ExamResult.published.is_(True))
                .order_by(AssessmentPlan.published_at.desc())
            )
        ).all()
        out.append(
            {
                "student_id": str(sid),
                "results": [
                    {
                        "plan_id": str(p.id),
                        "plan": p.name,
                        **service.result_out(r),
                        "remark": r.remark,
                    }
                    for r, p in rows
                ],
            }
        )
    return {"children": out}


@router.get("/results/{plan_id}/students/{student_id}/report-card.pdf", dependencies=[self_only()])
async def my_report_card(
    plan_id: uuid.UUID, student_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> Response:
    if student_id not in await _mine(db, actor):
        raise NotFound(code="record.not_found")
    plan = await db.get(AssessmentPlan, plan_id)
    r = (
        await db.execute(
            select(ExamResult).where(
                ExamResult.plan_id == plan_id,
                ExamResult.student_id == student_id,
                ExamResult.published.is_(True),
            )
        )
    ).scalar_one_or_none()
    if plan is None or r is None or not await module_on(db, plan.school_id, "exams"):
        raise NotFound(code="record.not_found")
    await audit_download(
        db,
        "exams.report_card",
        fmt="pdf",
        target_type="student",
        target_id=student_id,
        school_id=plan.school_id,
        plan_id=plan.id,
    )
    from app.modules.platform import settings_store

    att = await settings_store.read(
        db, request.app.state.registry, actor.org_id, plan.school_id, "attendance"
    )
    return Response(
        await service.report_card(db, plan, r, att),
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="report-card.pdf"'},
    )


class MyHpcIn(BaseModel):
    student_id: uuid.UUID
    year_id: uuid.UUID
    term: int = Field(ge=1, le=4)
    goal: Literal["health_wellbeing", "effective_communicator", "involved_learner"]
    level: Literal["beginning", "progressing", "proficient", "advanced"]
    note: str | None = Field(default=None, max_length=500)


@router.put("/hpc", dependencies=[self_only()])
async def my_hpc(body: MyHpcIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A pupil fills in the self part; a parent the parent part."""
    if body.student_id not in await _mine(db, actor):
        raise NotFound(code="record.not_found")
    st = await db.get(Student, body.student_id)
    enrolled = (
        await db.execute(
            select(Enrolment.id).where(
                Enrolment.student_id == body.student_id, Enrolment.year_id == body.year_id
            )
        )
    ).first()
    if st is None or not enrolled or not await module_on(db, st.school_id, "exams"):
        raise NotFound(code="record.not_found")
    acct = await db.get(UserAccount, actor.account_id)
    source = "self" if acct is not None and acct.person_id == st.person_id else "parent"
    await service.put_hpc(
        db, st, body.year_id, body.term, body.goal, source, body.level, body.note, actor.account_id
    )
    return {"source": source, "items": await service.hpc_of(db, st.id, body.year_id)}


@router.get("/hpc", dependencies=[self_only()])
async def my_hpc_view(
    student_id: uuid.UUID, actor: CurrentActor, db: TenantDB, year_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """The holistic progress card for this year: every part, and which part the caller fills."""
    from app.modules.academic.models import AcademicYear
    from app.modules.people.students import current_enrolment

    if student_id not in await _mine(db, actor):
        raise NotFound(code="record.not_found")
    st = await db.get(Student, student_id)
    if st is None or not await module_on(db, st.school_id, "exams"):
        raise NotFound(code="record.not_found")
    if year_id is None:
        e = await current_enrolment(db, student_id)
        if e is None:
            raise NotFound(code="record.not_found")
        year_id = e.year_id
    elif not (
        await db.execute(
            select(Enrolment.id).where(
                Enrolment.student_id == student_id, Enrolment.year_id == year_id
            )
        )
    ).first():
        raise NotFound(code="record.not_found")
    year = await db.get(AcademicYear, year_id)
    acct = await db.get(UserAccount, actor.account_id)
    return {
        "student_id": str(student_id),
        "year_id": str(year_id),
        "year": year.name if year else None,
        "my_part": "self" if acct is not None and acct.person_id == st.person_id else "parent",
        "goals": list(service.GOALS),
        "levels": list(service.LEVELS),
        "items": await service.hpc_of(db, student_id, year_id),
    }
