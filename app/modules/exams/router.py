"""/api/v1/exams: grade scales, assessment plans, mark sheets, results, report cards,
board exports and the holistic progress card."""

import uuid
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import Forbidden, NotFound
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.attendance.sheet import today
from app.modules.exams import engine, service
from app.modules.exams.models import (
    AssessmentComponent,
    AssessmentPlan,
    ExamResult,
    GradeScale,
    MarkSheet,
)
from app.modules.people.models import Enrolment, Student

router = APIRouter()
READ, PLAN, ENTER = "exams.read", "exams.plan.manage", "exams.marks.enter"
APPROVE, PUBLISH, HPC = "exams.marks.approve", "exams.results.publish", "exams.hpc.enter"


def _school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")


def _section(actor: Actor, code: str, section: Section) -> None:
    if not actor.scope_for(code).covers_section(section.school_id, section.id):
        raise NotFound(code="record.not_found")


async def _plan(
    db: TenantDB, actor: Actor, plan_id: uuid.UUID, code: str, whole_school: bool = True
) -> AssessmentPlan:
    plan = await db.get(AssessmentPlan, plan_id)
    if plan is None:
        raise NotFound(code="record.not_found")
    scope = actor.scope_for(code)
    if not (
        scope.covers_school(plan.school_id)
        if whole_school
        else scope.touches_school(plan.school_id)
    ):
        raise NotFound(code="record.not_found")
    return plan


async def _sheet(
    db: TenantDB, sheet_id: uuid.UUID
) -> tuple[MarkSheet, AssessmentComponent, Section]:
    sheet = await db.get(MarkSheet, sheet_id)
    if sheet is None:
        raise NotFound(code="record.not_found")
    comp = await db.get(AssessmentComponent, sheet.component_id)
    section = await db.get(Section, sheet.section_id)
    assert comp is not None and section is not None  # noqa: PT018
    return sheet, comp, section


async def _may_enter(db: TenantDB, actor: Actor, section: Section, subject_id: uuid.UUID) -> None:
    """The whole school's scope, or teaching this subject in this section."""
    if actor.scope_for(ENTER).covers_school(section.school_id):
        return
    if not actor.has(ENTER) or not await service.teaches(
        db, actor.account_id, section.id, subject_id, today()
    ):
        raise NotFound(code="record.not_found")


# Scales ---------------------------------------------------------------------------------


class BandIn(BaseModel):
    grade: str = Field(min_length=1, max_length=8)
    from_: int = Field(alias="from", ge=0, le=100)
    to: int = Field(ge=0, le=100)
    remark: str | None = Field(default=None, max_length=60)


class ScaleIn(BaseModel):
    school_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=60)
    bands: list[BandIn] = Field(min_length=1, max_length=20)


@router.get("/scales", dependencies=[require(READ)])
async def list_scales(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    await service.default_scale(db, actor.org_id)
    rows = (await db.execute(select(GradeScale).order_by(GradeScale.name))).scalars()
    scope = actor.scope_for(READ)
    return {
        "items": [
            service.scale_out(s)
            for s in rows
            if s.school_id is None or scope.touches_school(s.school_id)
        ]
    }


@router.post("/scales", status_code=201, dependencies=[require(PLAN)])
async def add_scale(body: ScaleIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    if body.school_id is None:
        if not actor.scope_for(PLAN).org:
            raise Forbidden(
                "An organisation-wide scale needs organisation access", code="access.denied"
            )
    else:
        _school(actor, PLAN, body.school_id)
    bands = [
        {"grade": b.grade, "from": b.from_, "to": b.to, "remark": b.remark} for b in body.bands
    ]
    engine.check_bands(bands)
    s = GradeScale(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        name=body.name,
        bands=bands,
        created_by=actor.account_id,
    )
    db.add(s)
    await db.flush()
    return service.scale_out(s)


# Plans ----------------------------------------------------------------------------------


class ComponentIn(BaseModel):
    code: str = Field(min_length=1, max_length=12, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["theory", "practical", "internal"]
    max_marks: Decimal = Field(gt=0, le=1000)
    weight: Decimal = Field(ge=0, le=100)
    term_id: uuid.UUID | None = None


class BestOfIn(BaseModel):
    of: list[str] = Field(min_length=2, max_length=10)
    count: int = Field(ge=1, le=10)
    weight: Decimal = Field(gt=0, le=100)


class PlanIn(BaseModel):
    year_id: uuid.UUID
    class_id: uuid.UUID
    name: str = Field(min_length=1, max_length=80)
    scale_id: uuid.UUID | None = None
    pass_percent: Decimal = Field(default=Decimal(33), ge=0, le=100)
    pass_each_kind: bool = False
    supplementary_max: int = Field(default=1, ge=0, le=5)
    components: list[ComponentIn] = Field(min_length=1, max_length=20)
    best_of: list[BestOfIn] = Field(default=[], max_length=5)


@router.post("/plans", status_code=201, dependencies=[require(PLAN)])
async def add_plan(body: PlanIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    year = await db.get(AcademicYear, body.year_id)
    cls = await db.get(SchoolClass, body.class_id)
    if year is None or cls is None:
        raise NotFound(code="record.not_found")
    _school(actor, PLAN, year.school_id)
    if body.scale_id is not None:
        sc = await db.get(GradeScale, body.scale_id)
        if sc is None or (sc.school_id is not None and sc.school_id != year.school_id):
            raise NotFound(code="record.not_found")
    plan = await service.create_plan(
        db,
        year,
        cls,
        body.name,
        body.scale_id,
        body.pass_percent,
        body.pass_each_kind,
        body.supplementary_max,
        [c.model_dump() for c in body.components],
        [{"of": g.of, "count": g.count, "weight": str(g.weight)} for g in body.best_of],
        actor.account_id,
    )
    return await service.plan_out(db, plan)


@router.get("/plans", dependencies=[require(READ)])
async def list_plans(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    year = await db.get(AcademicYear, year_id)
    if year is None or not actor.scope_for(READ).touches_school(year.school_id):
        raise NotFound(code="record.not_found")
    rows = (
        await db.execute(
            select(AssessmentPlan)
            .where(AssessmentPlan.year_id == year_id)
            .order_by(AssessmentPlan.name)
        )
    ).scalars()
    return {"items": [await service.plan_out(db, p) for p in rows]}


@router.get("/plans/{plan_id}", dependencies=[require(READ)])
async def get_plan(plan_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    return await service.plan_out(db, plan)


# Mark sheets ----------------------------------------------------------------------------


@router.get("/sheets", dependencies=[require(ENTER)])
async def open_sheet(
    component_id: uuid.UUID,
    section_id: uuid.UUID,
    subject_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, Any]:
    comp = await db.get(AssessmentComponent, component_id)
    section = await db.get(Section, section_id)
    if comp is None or section is None or comp.school_id != section.school_id:
        raise NotFound(code="record.not_found")
    await _may_enter(db, actor, section, subject_id)
    sheet = await service.sheet_for(db, comp, section, subject_id)
    return await service.sheet_out(db, sheet, comp, section, today())


class MarkIn(BaseModel):
    student_id: uuid.UUID
    marks: Decimal | None = Field(default=None, ge=0, le=1000)
    absent: bool = False
    exempt: bool = False
    remark: str | None = Field(default=None, max_length=200)


class MarksIn(BaseModel):
    marks: list[MarkIn] = Field(min_length=1, max_length=200)


@router.put("/sheets/{sheet_id}/marks", dependencies=[require(ENTER)])
async def save_marks(
    sheet_id: uuid.UUID, body: MarksIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    sheet, comp, section = await _sheet(db, sheet_id)
    await _may_enter(db, actor, section, sheet.subject_id)
    n = await service.save_marks(
        db, sheet, comp, section, [m.model_dump() for m in body.marks], today(), actor.account_id
    )
    return {"saved": n, **await service.sheet_out(db, sheet, comp, section, today())}


@router.post("/sheets/{sheet_id}/submit", dependencies=[require(ENTER)])
async def submit_sheet(sheet_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    sheet, _comp, section = await _sheet(db, sheet_id)
    await _may_enter(db, actor, section, sheet.subject_id)
    await service.submit(db, sheet, section, today(), actor.account_id)
    return {"id": str(sheet.id), "status": sheet.status}


@router.post("/sheets/{sheet_id}/approve", dependencies=[require(APPROVE)])
async def approve_sheet(sheet_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    sheet, _comp, section = await _sheet(db, sheet_id)
    _section(actor, APPROVE, section)
    await service.approve(db, sheet, actor.account_id)
    return {"id": str(sheet.id), "status": sheet.status}


class ReopenIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/sheets/{sheet_id}/reopen", dependencies=[require(APPROVE)])
async def reopen_sheet(
    sheet_id: uuid.UUID, body: ReopenIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    sheet, _comp, section = await _sheet(db, sheet_id)
    _section(actor, APPROVE, section)
    plan_id = (await db.get(AssessmentComponent, sheet.component_id)).plan_id  # type: ignore[union-attr]
    plan = await db.get(AssessmentPlan, plan_id)
    if (
        plan is not None
        and plan.published_at is not None
        and not actor.scope_for(PUBLISH).covers_school(plan.school_id)
    ):
        raise Forbidden(
            "Results are published; the office reopens these marks", code="exams.published"
        )
    await service.reopen(db, sheet, body.reason)
    return {"id": str(sheet.id), "status": sheet.status}


@router.get("/plans/{plan_id}/sheets", dependencies=[require(READ)])
async def plan_sheets(plan_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    comps = {c.id: c for c in await service.components(db, plan.id)}
    rows = (
        await db.execute(select(MarkSheet).where(MarkSheet.component_id.in_(list(comps))))
    ).scalars()
    scope = actor.scope_for(READ)
    return {
        "items": [
            {
                "id": str(s.id),
                "component": comps[s.component_id].code,
                "section_id": str(s.section_id),
                "subject_id": str(s.subject_id),
                "status": s.status,
            }
            for s in rows
            if scope.covers_section(plan.school_id, s.section_id)
        ]
    }


# Results --------------------------------------------------------------------------------


class ComputeIn(BaseModel):
    section_id: uuid.UUID | None = None


@router.post("/plans/{plan_id}/compute", dependencies=[require(APPROVE)])
async def compute(
    plan_id: uuid.UUID, body: ComputeIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, APPROVE, whole_school=False)
    stmt = select(Section).where(Section.class_id == plan.class_id)
    if body.section_id is not None:
        stmt = stmt.where(Section.id == body.section_id)
    sections = [
        s
        for s in (await db.execute(stmt)).scalars()
        if actor.scope_for(APPROVE).covers_section(s.school_id, s.id)
    ]
    if not sections:
        raise NotFound(code="record.not_found")
    return {"counts": await service.compute(db, plan, sections, today())}


@router.get("/plans/{plan_id}/results", dependencies=[require(READ)])
async def results(
    plan_id: uuid.UUID, actor: CurrentActor, db: TenantDB, section_id: uuid.UUID | None = None
) -> dict[str, object]:
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    stmt = select(ExamResult).where(ExamResult.plan_id == plan.id)
    if section_id is not None:
        stmt = stmt.where(ExamResult.section_id == section_id)
    scope = actor.scope_for(READ)
    rows = [
        r
        for r in (await db.execute(stmt)).scalars()
        if scope.covers_section(plan.school_id, r.section_id)
    ]
    return {"items": [service.result_out(r) for r in rows]}


class RemarkIn(BaseModel):
    remark: str | None = Field(default=None, max_length=300)


@router.put("/plans/{plan_id}/students/{student_id}/remark", dependencies=[require(APPROVE)])
async def set_remark(
    plan_id: uuid.UUID, student_id: uuid.UUID, body: RemarkIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, APPROVE, whole_school=False)
    r = (
        await db.execute(
            select(ExamResult).where(
                ExamResult.plan_id == plan.id, ExamResult.student_id == student_id
            )
        )
    ).scalar_one_or_none()
    if r is None or not actor.scope_for(APPROVE).covers_section(plan.school_id, r.section_id):
        raise NotFound(code="record.not_found")
    r.remark = body.remark
    return service.result_out(r) | {"remark": r.remark}


@router.post("/plans/{plan_id}/publish", dependencies=[require(PUBLISH)])
async def publish(plan_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, PUBLISH)
    n = await service.publish(db, plan, actor.account_id)
    return {"published": n}


@router.get("/plans/{plan_id}/students/{student_id}/report-card.pdf", dependencies=[require(READ)])
async def report_card(
    plan_id: uuid.UUID, student_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> Response:
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    r = (
        await db.execute(
            select(ExamResult).where(
                ExamResult.plan_id == plan.id, ExamResult.student_id == student_id
            )
        )
    ).scalar_one_or_none()
    if r is None or not actor.scope_for(READ).covers_section(plan.school_id, r.section_id):
        raise NotFound(code="record.not_found")
    return Response(
        await service.report_card(db, plan, r),
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="report-card.pdf"'},
    )


@router.get("/plans/{plan_id}/export", dependencies=[require(PUBLISH)])
async def export(
    plan_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    board: Literal["cbse", "cisce", "state"] = "cbse",
) -> Response:
    plan = await _plan(db, actor, plan_id, PUBLISH)
    return Response(
        await service.export_csv(db, plan, board),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="marks-{board}.csv"'},
    )


# Progress card --------------------------------------------------------------------------


class HpcIn(BaseModel):
    student_id: uuid.UUID
    year_id: uuid.UUID
    term: int = Field(ge=1, le=4)
    goal: Literal["health_wellbeing", "effective_communicator", "involved_learner"]
    source: Literal["teacher", "peer"] = "teacher"
    level: Literal["beginning", "progressing", "proficient", "advanced"]
    note: str | None = Field(default=None, max_length=500)


async def _student_section(
    db: TenantDB, student_id: uuid.UUID, year_id: uuid.UUID
) -> tuple[Student, Enrolment]:
    student = await db.get(Student, student_id)
    e = (
        await db.execute(
            select(Enrolment).where(
                Enrolment.student_id == student_id, Enrolment.year_id == year_id
            )
        )
    ).scalar_one_or_none()
    if student is None or e is None:
        raise NotFound(code="record.not_found")
    return student, e


@router.put("/hpc", dependencies=[require(HPC)])
async def put_hpc(body: HpcIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    student, e = await _student_section(db, body.student_id, body.year_id)
    if not actor.scope_for(HPC).covers_section(student.school_id, e.section_id):
        raise NotFound(code="record.not_found")
    await service.put_hpc(
        db,
        student,
        body.year_id,
        body.term,
        body.goal,
        body.source,
        body.level,
        body.note,
        actor.account_id,
    )
    return {"items": await service.hpc_of(db, student.id, body.year_id)}


@router.get("/students/{student_id}/hpc", dependencies=[require(READ)])
async def get_hpc(
    student_id: uuid.UUID, year_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    student, e = await _student_section(db, student_id, year_id)
    if not actor.scope_for(READ).covers_section(student.school_id, e.section_id):
        raise NotFound(code="record.not_found")
    return {"items": await service.hpc_of(db, student.id, year_id)}
