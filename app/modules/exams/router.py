"""/api/v1/exams: grade scales, assessment plans, mark sheets, results, report cards,
board exports and the holistic progress card."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core import sheets
from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.jobs import service as jobs
from app.core.text import Clean
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.access import job_actor
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.attendance.sheet import today
from app.modules.audit.writer import audit, audit_download
from app.modules.exams import engine, service
from app.modules.exams import jobs as exam_jobs
from app.modules.exams.models import (
    AssessmentComponent,
    AssessmentPlan,
    ExamResult,
    GradeScale,
    MarkEntry,
    MarkSheet,
    SupplementaryMark,
)
from app.modules.exams.settings import ExamsSettings
from app.modules.people.models import Enrolment, Student
from app.modules.people.students import full_name
from app.modules.platform import settings_store

router = APIRouter()


def _now() -> datetime:
    return datetime.now(UTC)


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


async def exam_rules(
    request: Request, db: TenantDB, org_id: uuid.UUID, school_id: uuid.UUID
) -> ExamsSettings:
    cfg: ExamsSettings = await settings_store.read(
        db, request.app.state.registry, org_id, school_id, "exams"
    )
    return cfg


async def attendance_rules(
    request: Request, db: TenantDB, org_id: uuid.UUID, school_id: uuid.UUID
) -> Any:
    """The school's attendance rules for the report card; none where attendance isn't
    part of this deployment."""
    return await service.attendance_rules(db, request.app.state.registry, org_id, school_id)


async def _day(db: TenantDB, comp: AssessmentComponent) -> date:
    """The day a sheet's pupils are listed for: the plan's last day, or today before it."""
    plan = await db.get(AssessmentPlan, comp.plan_id)
    assert plan is not None
    return await service.exam_day(db, plan, today())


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
    name: Annotated[str, Clean, Field(min_length=1, max_length=60)]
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
    await audit(
        db,
        "exams.scale.created",
        target_type="grade_scale",
        target_id=s.id,
        school_id=body.school_id,
        changes={"name": body.name, "bands": bands},
    )
    return service.scale_out(s)


class ScalePatch(BaseModel):
    name: Annotated[str | None, Clean] = Field(default=None, min_length=1, max_length=60)
    bands: list[BandIn] | None = Field(default=None, min_length=1, max_length=20)


async def _scale(db: TenantDB, actor: Actor, scale_id: uuid.UUID) -> GradeScale:
    s = await db.get(GradeScale, scale_id)
    if s is None:
        raise NotFound(code="record.not_found")
    if s.school_id is None:
        if not actor.scope_for(PLAN).org:
            raise Forbidden(
                "An organisation-wide scale needs organisation access", code="access.denied"
            )
    else:
        _school(actor, PLAN, s.school_id)
    return s


@router.patch("/scales/{scale_id}", dependencies=[require(PLAN)])
async def edit_scale(
    scale_id: uuid.UUID, body: ScalePatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Renames a scale or changes its bands. Bands are locked once a plan using the scale has
    published results, so a printed report card never disagrees with the system."""
    not_during_support(actor)
    s = await _scale(db, actor, scale_id)
    was = {"name": s.name, "bands": s.bands}
    if body.bands is not None:
        bands = [
            {"grade": b.grade, "from": b.from_, "to": b.to, "remark": b.remark} for b in body.bands
        ]
        engine.check_bands(bands)
        published = (
            await db.execute(
                select(AssessmentPlan.id).where(
                    AssessmentPlan.scale_id == s.id, AssessmentPlan.published_at.is_not(None)
                )
            )
        ).first()
        if published is not None:
            raise Conflict(
                "Results using this scale are published; make a new scale instead",
                code="exams.scale_in_use",
            )
        s.bands = bands
    if body.name is not None:
        s.name = body.name
    s.updated_by = actor.account_id
    await db.flush()
    now = {"name": s.name, "bands": s.bands}
    await audit(
        db,
        "exams.scale.changed",
        target_type="grade_scale",
        target_id=s.id,
        school_id=s.school_id,
        changes={k: {"from": was[k], "to": now[k]} for k in was if was[k] != now[k]},
    )
    return service.scale_out(s)


@router.delete("/scales/{scale_id}", status_code=204, dependencies=[require(PLAN)])
async def delete_scale(scale_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    not_during_support(actor)
    s = await _scale(db, actor, scale_id)
    used = (
        await db.execute(select(AssessmentPlan.id).where(AssessmentPlan.scale_id == s.id))
    ).first()
    if used is not None:
        raise Conflict("An exam plan uses this scale", code="exams.scale_in_use")
    await db.delete(s)
    await audit(db, "exams.scale.deleted", target_type="grade_scale", target_id=s.id)
    return Response(status_code=204)


# Plans ----------------------------------------------------------------------------------


class ComponentIn(BaseModel):
    code: str = Field(min_length=1, max_length=12, pattern=r"^[A-Za-z0-9_-]+$")
    name: Annotated[str, Clean, Field(min_length=1, max_length=80)]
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
    name: Annotated[str, Clean, Field(min_length=1, max_length=80)]
    scale_id: uuid.UUID | None = None
    pass_percent: Decimal = Field(default=Decimal(33), ge=0, le=100)
    pass_each_kind: bool = False
    supplementary_max: int = Field(default=1, ge=0, le=5)
    components: list[ComponentIn] = Field(min_length=1, max_length=20)
    best_of: list[BestOfIn] = Field(default=[], max_length=5)
    ends_on: date | None = None  # the last day of these exams; default the last term's end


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
        body.ends_on,
    )
    return await service.plan_out(db, plan)


class PlanEditIn(BaseModel):
    ends_on: date | None = None


@router.patch("/plans/{plan_id}", dependencies=[require(PLAN)])
async def edit_plan(
    plan_id: uuid.UUID, body: PlanEditIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Sets the last day the plan's exams cover."""
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, PLAN)
    await service.set_ends_on(db, plan, body.ends_on, actor.account_id)
    return await service.plan_out(db, plan)


# Exam settings ----------------------------------------------------------------------------


@router.get("/settings", dependencies=[require(READ)])
async def get_exam_settings(
    school_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    if not actor.scope_for(READ).touches_school(school_id):
        raise NotFound(code="record.not_found")
    cfg = await exam_rules(request, db, actor.org_id, school_id)
    return {"school_id": str(school_id), **cfg.model_dump(mode="json")}


class ExamSettingsIn(BaseModel):
    school_id: uuid.UUID
    best_of_five: bool | None = None
    best_of_five_grades: list[str] | None = Field(default=None, max_length=20)
    best_of_five_languages: int | None = Field(default=None, ge=0, le=2)
    grace_marks: bool | None = None
    grace_max_marks: int | None = Field(default=None, ge=1, le=20)
    grace_max_subjects: int | None = Field(default=None, ge=1, le=5)
    results_notice: bool | None = None
    results_by_sms_whatsapp: bool | None = None


@router.put("/settings", dependencies=[require(PLAN)])
async def put_exam_settings(
    body: ExamSettingsIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """The school's own exam rules: best of five, grace marks and telling families about
    results. Each change is recorded."""
    not_during_support(actor)
    _school(actor, PLAN, body.school_id)
    from app.modules.platform.lists import GRADE_CODES

    if body.best_of_five_grades is not None and not set(body.best_of_five_grades) <= set(
        GRADE_CODES
    ):
        raise ValidationFailed("Unknown class", code="exams.grades")
    for key, value in body.model_dump(exclude={"school_id"}, exclude_none=True).items():
        await settings_store.write(
            db,
            request.app.state.registry,
            actor.org_id,
            body.school_id,
            "exams",
            key,
            value,
            actor.account_id,
        )
    cfg = await exam_rules(request, db, actor.org_id, body.school_id)
    return {"school_id": str(body.school_id), **cfg.model_dump(mode="json")}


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
    return await service.sheet_out(db, sheet, comp, section, await _day(db, comp))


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
    day = await _day(db, comp)
    n = await service.save_marks(
        db, sheet, comp, section, [m.model_dump() for m in body.marks], day, actor.account_id
    )
    return {"saved": n, **await service.sheet_out(db, sheet, comp, section, day)}


def _n(d: Decimal) -> str:
    """80.00 as 80, 12.50 as 12.5."""
    return f"{d.normalize():f}"


SHEET_HEADER = ["roll_number", "admission_number", "name", "marks", "absent", "remark"]
YES = {"y", "yes", "ab", "abs", "absent", "a", "true", "1"}


@router.get("/sheets/{sheet_id}/download", dependencies=[require(ENTER)])
async def download_sheet(
    sheet_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    format: Literal["xlsx", "csv"] = "xlsx",
) -> Response:
    """The sheet's pupils with any marks so far, to fill in offline and upload back."""
    sheet, comp, section = await _sheet(db, sheet_id)
    await _may_enter(db, actor, section, sheet.subject_id)
    people = await service.takers(db, section, sheet.subject_id, await _day(db, comp))
    entries = {
        e.student_id: e
        for e in (
            await db.execute(select(MarkEntry).where(MarkEntry.sheet_id == sheet.id))
        ).scalars()
    }
    rows = []
    for st, p, e in sorted(people, key=lambda x: (x[2].roll_number or 999, x[1].first_name)):
        m = entries.get(st.id)
        rows.append(
            [
                e.roll_number,
                st.admission_number,
                full_name(p),
                float(m.marks) if m and m.marks is not None else None,
                "AB" if m and m.absent else "",
                m.remark if m and m.remark else "",
            ]
        )
    header = [*SHEET_HEADER[:3], f"marks (out of {_n(comp.max_marks)})", *SHEET_HEADER[4:]]
    await audit_download(
        db,
        "exams.mark_sheet",
        fmt=format,
        target_type="mark_sheet",
        target_id=sheet.id,
        rows=len(rows),
        school_id=sheet.school_id,
        section_id=section.id,
        subject_id=sheet.subject_id,
    )
    return sheets.download(header, rows, f"marks-{comp.code}-{section.name}", format, comp.code)


@router.post("/sheets/{sheet_id}/upload", dependencies=[require(ENTER)])
async def upload_sheet(
    sheet_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    check_only: bool = True,
) -> dict[str, Any]:
    """Marks from an Excel or CSV file (the downloaded sheet, filled in). Pupils are matched
    by admission number. Every row is checked first; with check_only false the marks are
    saved only if no row has a problem. Blank marks leave a pupil as they were."""
    not_during_support(actor)
    sheet, comp, section = await _sheet(db, sheet_id)
    await _may_enter(db, actor, section, sheet.subject_id)
    raw = await request.body()
    rows = sheets.read_rows(raw)
    if not rows:
        raise ValidationFailed("The file is empty", code="sheets.empty")
    head = [h.strip().lower() for h in rows[0]]

    def col(name: str) -> int | None:
        return next((i for i, h in enumerate(head) if h.startswith(name)), None)

    c_adm, c_marks, c_abs, c_rem = col("admission"), col("marks"), col("absent"), col("remark")
    if c_adm is None or c_marks is None:
        raise ValidationFailed(
            "The first row must have admission_number and marks columns",
            code="sheets.columns",
        )
    by_number = {
        st.admission_number.strip().lower(): st
        for st, _, _ in await service.takers(db, section, sheet.subject_id, await _day(db, comp))
    }

    def cell(r: list[str], i: int | None) -> str:
        return r[i].strip() if i is not None and i < len(r) else ""

    marks, errors, seen = [], [], set()
    for line, r in enumerate(rows[1:], start=2):
        number = cell(r, c_adm).lower()
        if not number:
            continue
        st = by_number.get(number)
        if st is None:
            errors.append({"row": line, "problem": f"{cell(r, c_adm)} isn't in this sheet"})
            continue
        if st.id in seen:
            errors.append({"row": line, "problem": f"{cell(r, c_adm)} appears twice"})
            continue
        seen.add(st.id)
        text, absent = cell(r, c_marks), cell(r, c_abs).lower() in YES
        if text.lower() in YES:
            text, absent = "", True
        value: Decimal | None = None
        if text:
            try:
                value = Decimal(text)
            except ArithmeticError:
                errors.append({"row": line, "problem": f"marks '{text}' isn't a number"})
                continue
            if value < 0 or value > comp.max_marks:
                errors.append({"row": line, "problem": f"marks run from 0 to {_n(comp.max_marks)}"})
                continue
            if absent:
                errors.append({"row": line, "problem": "give marks or absent, not both"})
                continue
        if value is None and not absent:
            continue
        marks.append(
            {
                "student_id": st.id,
                "marks": value,
                "absent": absent,
                "exempt": False,
                "remark": cell(r, c_rem)[:200] or None,
            }
        )
    out: dict[str, Any] = {"rows": len(marks), "errors": errors[:200], "saved": 0}
    if errors or check_only or not marks:
        await audit(
            db,
            "exams.marks.upload_checked",
            target_type="mark_sheet",
            target_id=sheet.id,
            school_id=sheet.school_id,
            changes={"rows": len(marks), "problems": len(errors), "check_only": check_only},
        )
        return out
    out["saved"] = await service.save_marks(
        db, sheet, comp, section, marks, await _day(db, comp), actor.account_id, via="upload"
    )
    return out


@router.post("/sheets/{sheet_id}/submit", dependencies=[require(ENTER)])
async def submit_sheet(sheet_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    sheet, comp, section = await _sheet(db, sheet_id)
    await _may_enter(db, actor, section, sheet.subject_id)
    await service.submit(db, sheet, section, await _day(db, comp), actor.account_id)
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
    plan_id: uuid.UUID,
    body: ComputeIn,
    request: Request,
    response: Response,
    actor: CurrentActor,
    db: TenantDB,
    background: bool = False,
) -> dict[str, Any]:
    """With background=true the work is queued (202) and followed at GET /jobs/{id}."""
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
    cfg = await exam_rules(request, db, actor.org_id, plan.school_id)
    if background:
        service.not_published(plan, "work the results out again", [s.id for s in sections])
        job = await jobs.enqueue(
            db,
            exam_jobs.COMPUTE,
            {
                "plan_id": str(plan.id),
                "section_ids": [str(x.id) for x in sections],
                "on": today().isoformat(),
                "settings": cfg.model_dump(mode="json"),
            },
            org_id=actor.org_id,
            account_id=actor.account_id,
            school_id=plan.school_id,
        )
        response.status_code = 202
        return jobs.accepted(job)
    counts = await service.compute(db, plan, sections, today(), cfg=cfg)
    await audit(
        db,
        "exams.results.computed",
        target_type="assessment_plan",
        target_id=plan.id,
        school_id=plan.school_id,
        changes={"sections": [str(s.id) for s in sections], "counts": counts},
    )
    return {"counts": counts}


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
    was = r.remark
    r.remark = body.remark
    if was != r.remark:
        await audit(
            db,
            "exams.remark.changed",
            target_type="student",
            target_id=student_id,
            school_id=plan.school_id,
            changes={"plan_id": str(plan.id), "remark": {"from": was, "to": r.remark}},
        )
    return service.result_out(r) | {"remark": r.remark}


class SupplementaryIn(BaseModel):
    subject: str = Field(min_length=1, max_length=20)
    marks: Decimal | None = Field(default=None, ge=0, le=1000)
    max_marks: Decimal = Field(default=Decimal(100), gt=0, le=1000)
    absent: bool = False


def _failed(r: ExamResult) -> list[str]:
    return [
        s["subject"]
        for s in r.subjects
        if not s.get("passed") and not s.get("exempt") and not s.get("left_out")
    ]


def _supp_out(m: SupplementaryMark) -> dict[str, Any]:
    return {
        "marks": str(m.marks) if m.marks is not None else None,
        "max_marks": str(m.max_marks),
        "absent": m.absent,
        "status": m.status,
    }


@router.get("/plans/{plan_id}/supplementary", dependencies=[require(READ)])
async def supplementary_list(
    plan_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    """Pupils sitting a supplementary exam, with the subjects they didn't pass and any
    supplementary marks so far."""
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    scope = actor.scope_for(READ)
    rows = [
        r
        for r in (
            await db.execute(
                select(ExamResult).where(
                    ExamResult.plan_id == plan.id,
                    ExamResult.result.in_(("supplementary", "supp_passed", "fail")),
                )
            )
        ).scalars()
        if scope.covers_section(plan.school_id, r.section_id)
    ]
    entries: dict[uuid.UUID, dict[str, Any]] = {}
    for m in (
        await db.execute(select(SupplementaryMark).where(SupplementaryMark.plan_id == plan.id))
    ).scalars():
        entries.setdefault(m.student_id, {})[m.subject] = _supp_out(m)
    items = []
    for r in rows:
        if r.result == "fail" and r.student_id not in entries:
            continue  # failed outright, no supplementary
        items.append(
            {
                **service.result_out(r),
                "failed": _failed(r),
                "entries": entries.get(r.student_id, {}),
            }
        )
    return {"items": items}


async def _supp_result(
    db: TenantDB, actor: Actor, plan: AssessmentPlan, student_id: uuid.UUID
) -> ExamResult:
    r = (
        await db.execute(
            select(ExamResult).where(
                ExamResult.plan_id == plan.id, ExamResult.student_id == student_id
            )
        )
    ).scalar_one_or_none()
    if r is None or not actor.scope_for(APPROVE).covers_section(plan.school_id, r.section_id):
        raise NotFound(code="record.not_found")
    if r.result not in ("supplementary", "supp_passed", "fail"):
        raise Conflict("This pupil has no supplementary exam", code="exams.no_supplementary")
    return r


async def _supp_row(
    db: TenantDB, plan: AssessmentPlan, student_id: uuid.UUID, subject: str
) -> SupplementaryMark | None:
    return (
        await db.execute(
            select(SupplementaryMark).where(
                SupplementaryMark.plan_id == plan.id,
                SupplementaryMark.student_id == student_id,
                SupplementaryMark.subject == subject,
            )
        )
    ).scalar_one_or_none()


@router.put("/plans/{plan_id}/students/{student_id}/supplementary", dependencies=[require(APPROVE)])
async def put_supplementary(
    plan_id: uuid.UUID,
    student_id: uuid.UUID,
    body: SupplementaryIn,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, Any]:
    """Records a supplementary exam in a subject the pupil didn't pass. The mark counts
    only once someone else approves it. max_marks is what the supplementary paper is out
    of (the theory paper, say 80 under CBSE); the internal marks the pupil has stay."""
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, APPROVE, whole_school=False)
    r = await _supp_result(db, actor, plan, student_id)
    if body.subject not in _failed(r):
        raise ValidationFailed(
            "A supplementary exam is only for a subject not passed", code="exams.not_failed"
        )
    if (body.marks is None) == (not body.absent):
        raise ValidationFailed("Give marks or absent", code="exams.marks_and_absent")
    if body.marks is not None and body.marks > body.max_marks:
        raise ValidationFailed(
            f"Marks run from 0 to {_n(body.max_marks)}", code="exams.marks_range"
        )
    row = await _supp_row(db, plan, student_id, body.subject)
    if row is not None and row.status == "approved":
        raise Conflict(
            "This supplementary mark is approved and counts in the result",
            code="exams.supp_approved",
        )
    if row is None:
        row = SupplementaryMark(
            id=uuid7(),
            org_id=plan.org_id,
            school_id=plan.school_id,
            plan_id=plan.id,
            student_id=student_id,
            subject=body.subject,
            max_marks=body.max_marks,
            status="entered",
            editors=[],
            created_by=actor.account_id,
        )
        db.add(row)
    row.marks, row.max_marks, row.absent = body.marks, body.max_marks, body.absent
    if str(actor.account_id) not in (row.editors or []):
        row.editors = [*(row.editors or []), str(actor.account_id)]
    row.updated_by = actor.account_id
    await db.flush()
    await audit(
        db,
        "exams.supplementary.recorded",
        target_type="student",
        target_id=student_id,
        changes={"subject": body.subject, "marks": str(body.marks), "absent": body.absent},
    )
    return service.result_out(r) | {"entry": {"subject": body.subject, **_supp_out(row)}}


@router.post(
    "/plans/{plan_id}/students/{student_id}/supplementary/{subject}/approve",
    dependencies=[require(APPROVE)],
)
async def approve_supplementary(
    plan_id: uuid.UUID,
    student_id: uuid.UUID,
    subject: str,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, Any]:
    """A second person approves a supplementary mark; the pupil's result is then worked out
    again. On published results the new result shows to the family straight away."""
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, APPROVE, whole_school=False)
    r = await _supp_result(db, actor, plan, student_id)
    row = await _supp_row(db, plan, student_id, subject)
    if row is None:
        raise NotFound(code="record.not_found")
    if row.status == "approved":
        raise Conflict("This supplementary mark is already approved", code="exams.supp_approved")
    entered = {uuid.UUID(str(x)) for x in (row.editors or [])} | {
        x for x in (row.created_by, row.updated_by) if x is not None
    }
    if actor.account_id in entered:
        raise Forbidden("Someone who didn't enter this mark approves it", code="exams.self_approve")
    row.status, row.approved_by, row.approved_at = "approved", actor.account_id, _now()
    await db.flush()
    await audit(
        db,
        "exams.supplementary.approved",
        target_type="student",
        target_id=student_id,
        changes={"subject": subject, "marks": str(row.marks), "absent": row.absent},
    )
    section = await db.get(Section, r.section_id)
    assert section is not None
    cfg = await exam_rules(request, db, actor.org_id, plan.school_id)
    await service.compute(db, plan, [section], today(), only=student_id, cfg=cfg)
    await db.refresh(r)
    return service.result_out(r)


class UnpublishIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/plans/{plan_id}/unpublish", dependencies=[require(PUBLISH)])
async def unpublish(
    plan_id: uuid.UUID, body: UnpublishIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Takes published results back from families so marks can be corrected."""
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, PUBLISH)
    n = await service.unpublish(db, plan, body.reason, actor.account_id)
    return {"unpublished": n}


class PublishIn(BaseModel):
    # Only these sections, the rest later; left out, every section of the class at once.
    section_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=50)


@router.get("/plans/{plan_id}/readiness", dependencies=[require(READ)])
async def readiness(plan_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """Each section: pupils due a result, how many aren't worked out or are incomplete,
    and whether it's published."""
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    scope = actor.scope_for(READ)
    secs = [
        s
        for s in await service.class_sections(db, plan)
        if scope.covers_section(plan.school_id, s.id)
    ]
    return {
        "ends_on": (await service.plan_end(db, plan)).isoformat(),
        "sections": await service.readiness(db, plan, secs, today()),
    }


@router.post("/plans/{plan_id}/publish", dependencies=[require(PUBLISH)])
async def publish(
    plan_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    body: PublishIn | None = None,
    background: bool = False,
) -> dict[str, Any]:
    """With background=true the readiness check and the publishing run in a job (202); the
    results notice to families goes out from it as it does here."""
    not_during_support(actor)
    plan = await _plan(db, actor, plan_id, PUBLISH)
    if background:
        ids = [str(x) for x in body.section_ids] if body and body.section_ids else None
        params = {"plan_id": str(plan.id), "section_ids": ids, "on": today().isoformat()}
        return await job_actor.start(db, actor, response, exam_jobs.PUBLISH, params, plan.school_id)
    n = await service.publish(
        db, plan, actor.account_id, today(), body.section_ids if body else None
    )
    return {"published": n}


@router.get("/plans/{plan_id}/students/{student_id}/report-card.pdf", dependencies=[require(READ)])
async def report_card(
    plan_id: uuid.UUID, student_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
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
    await audit_download(
        db,
        "exams.report_card",
        fmt="pdf",
        target_type="student",
        target_id=student_id,
        school_id=plan.school_id,
        plan_id=plan.id,
    )
    att = await attendance_rules(request, db, actor.org_id, plan.school_id)
    return Response(
        await service.report_card(db, plan, r, att),
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="report-card.pdf"'},
    )


@router.get("/plans/{plan_id}/export", dependencies=[require(PUBLISH)])
async def export(
    plan_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    board: Literal["cbse", "cisce", "state"] = "cbse",
    format: Literal["csv", "xlsx"] = "csv",
    background: bool = False,
) -> Any:
    """The marks in the board's columns; with background=true a job makes the file (202)."""
    plan = await _plan(db, actor, plan_id, PUBLISH)
    if background:
        params = {"plan_id": str(plan.id), "board": board, "format": format}
        return await job_actor.start(db, actor, response, exam_jobs.EXPORT, params, plan.school_id)
    data, name, media, _n = await exam_jobs.board_file(db, plan, board, format)
    return Response(
        data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@router.post("/plans/{plan_id}/report-cards", dependencies=[require(READ)])
async def report_cards(
    plan_id: uuid.UUID,
    section_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    background: bool = False,
) -> Any:
    """Every report card of a section in one zip, a PDF per pupil. A whole section is heavy,
    so with background=true a job makes the zip (202) and the starter downloads it."""
    plan = await _plan(db, actor, plan_id, READ, whole_school=False)
    section = await db.get(Section, section_id)
    if (
        section is None
        or section.class_id != plan.class_id
        or not actor.scope_for(READ).covers_section(plan.school_id, section.id)
    ):
        raise NotFound(code="record.not_found")
    att = await attendance_rules(request, db, actor.org_id, plan.school_id)
    if background:
        params = {
            "plan_id": str(plan.id),
            "section_id": str(section.id),
            "attendance": att.model_dump(mode="json") if att is not None else None,
        }
        return await job_actor.start(
            db, actor, response, exam_jobs.REPORT_CARDS, params, plan.school_id
        )
    data, name, _n = await exam_jobs.report_cards_zip(db, plan, section, att)
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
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
