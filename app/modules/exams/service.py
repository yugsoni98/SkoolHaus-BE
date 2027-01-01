"""Scales, plans, mark sheets, results, report cards, exports and progress card inputs."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csvout import to_csv
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.pdf import text_pdf
from app.modules.academic.models import (
    AcademicTerm,
    AcademicYear,
    ClassSubject,
    SchoolClass,
    Section,
    Subject,
    TeachingAssignment,
)
from app.modules.attendance.sheet import roster, today
from app.modules.audit.writer import audit
from app.modules.exams import engine
from app.modules.exams.models import (
    AssessmentComponent,
    AssessmentPlan,
    ExamResult,
    GradeScale,
    HpcEntry,
    MarkEntry,
    MarkSheet,
    SupplementaryMark,
)
from app.modules.exams.settings import ExamsSettings

if TYPE_CHECKING:
    from app.modules.attendance.settings import AttendanceSettings
from app.modules.identity.models import Person
from app.modules.people.models import ElectiveChoice, Enrolment, Student
from app.modules.people.students import full_name
from app.modules.platform.logo import logo_image
from app.modules.platform.models import School

KINDS = ("theory", "practical", "internal")
GOALS = ("health_wellbeing", "effective_communicator", "involved_learner")
SOURCES = ("self", "peer", "teacher", "parent")
LEVELS = ("beginning", "progressing", "proficient", "advanced")


# Scales ---------------------------------------------------------------------------------


async def default_scale(db: AsyncSession, org_id: uuid.UUID) -> GradeScale:
    row = (
        await db.execute(
            select(GradeScale).where(
                GradeScale.name == "CBSE nine-point", GradeScale.school_id.is_(None)
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = GradeScale(id=uuid7(), org_id=org_id, name="CBSE nine-point", bands=engine.CBSE_BANDS)
        db.add(row)
        await db.flush()
    return row


def scale_out(s: GradeScale) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "school_id": str(s.school_id) if s.school_id else None,
        "name": s.name,
        "bands": s.bands,
    }


# Plans ----------------------------------------------------------------------------------


async def create_plan(
    db: AsyncSession,
    year: AcademicYear,
    cls: SchoolClass,
    name: str,
    scale_id: uuid.UUID | None,
    pass_percent: Decimal,
    pass_each_kind: bool,
    supplementary_max: int,
    components: list[dict[str, Any]],
    best_of: list[dict[str, Any]],
    actor_id: uuid.UUID | None,
    ends_on: date | None = None,
) -> AssessmentPlan:
    if cls.year_id != year.id:
        raise NotFound(code="record.not_found")
    check_ends_on(year, ends_on)
    comps = [
        engine.Comp(c["code"], c["kind"], Decimal(str(c["max_marks"])), Decimal(str(c["weight"])))
        for c in components
    ]
    if len({c.code for c in comps}) != len(comps):
        raise ValidationFailed("Each component has its own code", code="exams.codes")
    if any(c.kind not in KINDS for c in comps):
        raise ValidationFailed("Kinds are theory, practical or internal", code="exams.kind")
    engine.check_weights(comps, best_of)
    scale = await db.get(GradeScale, scale_id) if scale_id else await default_scale(db, year.org_id)
    if scale is None:
        raise NotFound(code="record.not_found")
    dup = (
        await db.execute(
            select(AssessmentPlan.id).where(
                AssessmentPlan.year_id == year.id,
                AssessmentPlan.class_id == cls.id,
                AssessmentPlan.name == name,
            )
        )
    ).first()
    if dup:
        raise Conflict("This class already has a plan with that name", code="exams.plan_exists")
    plan = AssessmentPlan(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        class_id=cls.id,
        name=name,
        scale_id=scale.id,
        pass_percent=pass_percent,
        pass_each_kind=pass_each_kind,
        supplementary_max=supplementary_max,
        best_of=best_of,
        ends_on=ends_on,
        created_by=actor_id,
    )
    db.add(plan)
    await db.flush()
    await audit(
        db,
        "exams.plan.created",
        target_type="assessment_plan",
        target_id=plan.id,
        school_id=plan.school_id,
        changes={
            "name": name,
            "class_id": str(cls.id),
            "year_id": str(year.id),
            "scale_id": str(scale.id),
            "pass_percent": str(pass_percent),
            "pass_each_kind": pass_each_kind,
            "supplementary_max": supplementary_max,
            "components": [
                {k: str(c[k]) for k in ("code", "kind", "max_marks", "weight")} for c in components
            ],
            "best_of": best_of,
            "ends_on": ends_on.isoformat() if ends_on else None,
        },
    )
    for i, c in enumerate(components):
        db.add(
            AssessmentComponent(
                id=uuid7(),
                org_id=plan.org_id,
                school_id=plan.school_id,
                plan_id=plan.id,
                code=c["code"],
                name=c["name"],
                kind=c["kind"],
                max_marks=Decimal(str(c["max_marks"])),
                weight=Decimal(str(c["weight"])),
                term_id=c.get("term_id"),
                position=i,
                created_by=actor_id,
            )
        )
    await db.flush()
    return plan


def check_ends_on(year: AcademicYear, ends_on: date | None) -> None:
    if ends_on is not None and not year.start_date <= ends_on <= year.end_date:
        raise ValidationFailed("The exams end within the year", code="exams.ends_on")


async def set_ends_on(
    db: AsyncSession, plan: AssessmentPlan, ends_on: date | None, actor_id: uuid.UUID | None
) -> AssessmentPlan:
    """Changes the plan's last day. Which pupils get results depends on it, so not while
    any results are published."""
    not_published(plan, "change the day the exams end")
    year = await db.get(AcademicYear, plan.year_id)
    assert year is not None
    check_ends_on(year, ends_on)
    was = plan.ends_on
    plan.ends_on, plan.updated_by = ends_on, actor_id
    if was != ends_on:
        await audit(
            db,
            "exams.plan.changed",
            target_type="assessment_plan",
            target_id=plan.id,
            school_id=plan.school_id,
            changes={
                "ends_on": {
                    "from": was.isoformat() if was else None,
                    "to": ends_on.isoformat() if ends_on else None,
                }
            },
        )
    return plan


async def components(db: AsyncSession, plan_id: uuid.UUID) -> list[AssessmentComponent]:
    return list(
        (
            await db.execute(
                select(AssessmentComponent)
                .where(AssessmentComponent.plan_id == plan_id)
                .order_by(AssessmentComponent.position)
            )
        ).scalars()
    )


async def plan_out(db: AsyncSession, p: AssessmentPlan) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "year_id": str(p.year_id),
        "class_id": str(p.class_id),
        "name": p.name,
        "scale_id": str(p.scale_id),
        "pass_percent": f"{p.pass_percent:.2f}",
        "pass_each_kind": p.pass_each_kind,
        "supplementary_max": p.supplementary_max,
        "best_of": p.best_of,
        "published": p.published_at is not None,
        "published_sections": list(p.published_sections or []),
        "ends_on": p.ends_on.isoformat() if p.ends_on else None,
        "components": [
            {
                "id": str(c.id),
                "code": c.code,
                "name": c.name,
                "kind": c.kind,
                "max_marks": f"{c.max_marks:.2f}",
                "weight": f"{c.weight:.2f}",
            }
            for c in await components(db, p.id)
        ],
    }


async def subject_lines(db: AsyncSession, cls: SchoolClass, section: Section) -> list[ClassSubject]:
    """The marked subjects of the class that apply to this section."""
    rows = (
        await db.execute(
            select(ClassSubject).where(
                ClassSubject.class_id == cls.id, ClassSubject.assessed == "marks"
            )
        )
    ).scalars()
    return [r for r in rows if not r.section_ids or str(section.id) in r.section_ids]


async def marked_subjects(db: AsyncSession, cls: SchoolClass, section: Section) -> list[uuid.UUID]:
    return [ln.subject_id for ln in await subject_lines(db, cls, section)]


async def choices_of(
    db: AsyncSession, enrolment_ids: list[uuid.UUID]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    out: dict[uuid.UUID, set[uuid.UUID]] = {}
    if enrolment_ids:
        for c in (
            await db.execute(
                select(ElectiveChoice).where(ElectiveChoice.enrolment_id.in_(enrolment_ids))
            )
        ).scalars():
            out.setdefault(c.enrolment_id, set()).add(c.class_subject_id)
    return out


def takes(line: ClassSubject, e: Enrolment, chosen: set[uuid.UUID]) -> bool:
    """Compulsory subjects for the pupil's stream, and the electives they chose."""
    if line.stream_ids and (e.stream_id is None or str(e.stream_id) not in line.stream_ids):
        return False
    if line.requirement == "elective":
        return line.id in chosen
    return True


async def takers(
    db: AsyncSession, section: Section, subject_id: uuid.UUID, on: date
) -> list[tuple[Student, Person, Enrolment]]:
    """The section's pupils who take this subject."""
    cls = await db.get(SchoolClass, section.class_id)
    assert cls is not None
    lines = [ln for ln in await subject_lines(db, cls, section) if ln.subject_id == subject_id]
    people = await roster(db, section, on)
    chosen = await choices_of(db, [e.id for _, _, e in people])
    return [
        (s, p, e)
        for s, p, e in people
        if any(takes(ln, e, chosen.get(e.id, set())) for ln in lines)
    ]


# Mark sheets ----------------------------------------------------------------------------


async def teaches(
    db: AsyncSession, account_id: uuid.UUID, section_id: uuid.UUID, subject_id: uuid.UUID, on: date
) -> bool:
    return (
        await db.execute(
            select(TeachingAssignment.id).where(
                TeachingAssignment.account_id == account_id,
                TeachingAssignment.section_id == section_id,
                TeachingAssignment.subject_id == subject_id,
                TeachingAssignment.valid_from <= on,
                (TeachingAssignment.valid_until.is_(None)) | (TeachingAssignment.valid_until >= on),
            )
        )
    ).first() is not None


async def sheet_for(
    db: AsyncSession, comp: AssessmentComponent, section: Section, subject_id: uuid.UUID
) -> MarkSheet:
    plan = await db.get(AssessmentPlan, comp.plan_id)
    assert plan is not None
    if section.class_id != plan.class_id:
        raise NotFound(code="record.not_found")
    cls = await db.get(SchoolClass, plan.class_id)
    assert cls is not None
    if subject_id not in await marked_subjects(db, cls, section):
        raise ValidationFailed(
            "That subject isn't marked in this section", code="exams.subject_not_marked"
        )
    await db.execute(
        insert(MarkSheet)
        .values(
            id=uuid7(),
            org_id=comp.org_id,
            school_id=comp.school_id,
            component_id=comp.id,
            section_id=section.id,
            subject_id=subject_id,
        )
        .on_conflict_do_nothing()
    )
    row = (
        await db.execute(
            select(MarkSheet).where(
                MarkSheet.component_id == comp.id,
                MarkSheet.section_id == section.id,
                MarkSheet.subject_id == subject_id,
            )
        )
    ).scalar_one()
    return row


async def sheet_out(
    db: AsyncSession, sheet: MarkSheet, comp: AssessmentComponent, section: Section, on: date
) -> dict[str, Any]:
    people = await takers(db, section, sheet.subject_id, on)
    entries = {
        e.student_id: e
        for e in (
            await db.execute(select(MarkEntry).where(MarkEntry.sheet_id == sheet.id))
        ).scalars()
    }
    return {
        "id": str(sheet.id),
        "component": comp.code,
        "max_marks": f"{comp.max_marks:.2f}",
        "section_id": str(section.id),
        "subject_id": str(sheet.subject_id),
        "status": sheet.status,
        "students": [
            {
                "student_id": str(s.id),
                "name": full_name(p),
                "roll_number": e.roll_number,
                "marks": str(entries[s.id].marks)
                if s.id in entries and entries[s.id].marks is not None
                else None,
                "absent": entries[s.id].absent if s.id in entries else False,
                "exempt": entries[s.id].exempt if s.id in entries else False,
            }
            for s, p, e in people
        ],
    }


async def save_marks(
    db: AsyncSession,
    sheet: MarkSheet,
    comp: AssessmentComponent,
    section: Section,
    rows: list[dict[str, Any]],
    on: date,
    actor_id: uuid.UUID | None,
    via: str = "form",
) -> int:
    if sheet.status != "open":
        raise Conflict(
            "This sheet is submitted; reopen it to change marks", code="exams.sheet_closed"
        )
    ids = {s.id for s, _, _ in await takers(db, section, sheet.subject_id, on)}
    values = []
    for r in rows:
        if r["student_id"] not in ids:
            raise ValidationFailed("A pupil isn't in this section", code="exams.not_in_section")
        m = r.get("marks")
        if m is not None and (Decimal(str(m)) < 0 or Decimal(str(m)) > comp.max_marks):
            raise ValidationFailed(
                f"Marks run from 0 to {comp.max_marks}", code="exams.marks_range"
            )
        if m is not None and (r.get("absent") or r.get("exempt")):
            raise ValidationFailed(
                "Give marks, absent or exempt, not two of them", code="exams.marks_and_absent"
            )
        values.append(
            {
                "id": uuid7(),
                "org_id": sheet.org_id,
                "school_id": sheet.school_id,
                "sheet_id": sheet.id,
                "student_id": r["student_id"],
                "marks": None if m is None else Decimal(str(m)),
                "absent": bool(r.get("absent")),
                "exempt": bool(r.get("exempt")),
                "remark": r.get("remark"),
                "created_by": actor_id,
                "updated_by": actor_id,
            }
        )
    if values and actor_id is not None and str(actor_id) not in (sheet.editors or []):
        sheet.editors = [*(sheet.editors or []), str(actor_id)]
    if values:
        before = {
            e.student_id: e
            for e in (
                await db.execute(
                    select(MarkEntry).where(
                        MarkEntry.sheet_id == sheet.id,
                        MarkEntry.student_id.in_([v["student_id"] for v in values]),
                    )
                )
            ).scalars()
        }
        changed = []
        for v in values:
            old = before.get(v["student_id"])
            was = _mark_value(old.marks, old.absent, old.exempt, old.remark) if old else None
            now = _mark_value(v["marks"], v["absent"], v["exempt"], v["remark"])
            if was != now:
                changed.append({"student_id": str(v["student_id"]), "from": was, "to": now})
        ins = insert(MarkEntry).values(values)
        await db.execute(
            ins.on_conflict_do_update(
                index_elements=["sheet_id", "student_id"],
                set_={
                    k: ins.excluded[k]
                    for k in ("marks", "absent", "exempt", "remark", "updated_by")
                },
            )
        )
        await audit(
            db,
            "exams.marks.saved",
            target_type="mark_sheet",
            target_id=sheet.id,
            school_id=sheet.school_id,
            changes={
                "via": via,
                "component": comp.code,
                "section_id": str(section.id),
                "subject_id": str(sheet.subject_id),
                "rows": len(values),
                "changed": changed,
            },
        )
    return len(values)


def _mark_value(
    marks: Decimal | None, absent: bool, exempt: bool, remark: str | None
) -> dict[str, Any]:
    """One pupil's entry as the audit log keeps it."""
    return {
        "marks": None if marks is None else f"{Decimal(marks).normalize():f}",
        "absent": bool(absent),
        "exempt": bool(exempt),
        "remark": remark,
    }


async def submit(
    db: AsyncSession, sheet: MarkSheet, section: Section, on: date, actor_id: uuid.UUID | None
) -> MarkSheet:
    if sheet.status != "open":
        raise Conflict("This sheet is already submitted", code="exams.sheet_closed")
    ids = {s.id for s, _, _ in await takers(db, section, sheet.subject_id, on)}
    have = {
        e.student_id
        for e in (
            await db.execute(select(MarkEntry).where(MarkEntry.sheet_id == sheet.id))
        ).scalars()
        if e.marks is not None or e.absent or e.exempt
    }
    if ids - have:
        raise Conflict(
            "Some pupils have no marks yet",
            code="exams.sheet_incomplete",
            details={"missing": len(ids - have)},
        )
    sheet.status, sheet.submitted_by, sheet.submitted_at = "submitted", actor_id, datetime.now(UTC)
    await audit(
        db,
        "exams.sheet.submitted",
        target_type="mark_sheet",
        target_id=sheet.id,
        school_id=sheet.school_id,
        changes={"from": "open", "to": "submitted", "pupils": len(ids)},
    )
    return sheet


async def entered_by(db: AsyncSession, sheet: MarkSheet) -> set[uuid.UUID]:
    """Everyone who entered, changed or submitted marks on the sheet."""
    out = {uuid.UUID(str(x)) for x in (sheet.editors or [])}
    for c, u in (
        await db.execute(
            select(MarkEntry.created_by, MarkEntry.updated_by).where(MarkEntry.sheet_id == sheet.id)
        )
    ).all():
        out |= {x for x in (c, u) if x is not None}
    if sheet.submitted_by is not None:
        out.add(sheet.submitted_by)
    return out


async def approve(db: AsyncSession, sheet: MarkSheet, actor_id: uuid.UUID | None) -> MarkSheet:
    if sheet.status != "submitted":
        raise Conflict("Only a submitted sheet can be approved", code="exams.not_submitted")
    if actor_id is not None and actor_id in await entered_by(db, sheet):
        raise Forbidden(
            "Someone who didn't enter or submit these marks approves them",
            code="exams.self_approve",
        )
    sheet.status, sheet.approved_by, sheet.approved_at = "approved", actor_id, datetime.now(UTC)
    await audit(db, "exams.sheet.approved", target_type="mark_sheet", target_id=sheet.id)
    return sheet


def not_published(plan: AssessmentPlan, what: str, sections: list[uuid.UUID] | None = None) -> None:
    """Published results change only after someone unpublishes them, so parents never see
    a half-worked result. With sections given, only those sections' results count: a plan
    published for 6 A can still be worked out for 6 B."""
    shown = {str(x) for x in plan.published_sections or []}
    hit = (
        plan.published_at is not None
        if sections is None
        else any(str(x) in shown for x in sections)
    )
    if hit:
        raise Conflict(
            f"Results are published; unpublish them first to {what}",
            code="exams.published",
        )


async def reopen(db: AsyncSession, sheet: MarkSheet, reason: str) -> MarkSheet:
    if sheet.status == "open":
        raise Conflict("This sheet is already open", code="exams.sheet_open")
    comp = await db.get(AssessmentComponent, sheet.component_id)
    plan = await db.get(AssessmentPlan, comp.plan_id) if comp else None
    if plan is not None:
        not_published(plan, "reopen marks", [sheet.section_id])
    before = sheet.status
    sheet.status, sheet.approved_by, sheet.approved_at = "open", None, None
    await audit(
        db,
        "exams.sheet.reopened",
        target_type="mark_sheet",
        target_id=sheet.id,
        changes={"from": before, "reason": reason},
    )
    return sheet


# Results --------------------------------------------------------------------------------


async def plan_end(db: AsyncSession, plan: AssessmentPlan) -> date:
    """The last day the plan's exams cover: the day set on the plan, else the end of the
    latest term its components belong to, else the end of the year."""
    if plan.ends_on is not None:
        return plan.ends_on
    terms = {c.term_id for c in await components(db, plan.id) if c.term_id is not None}
    if terms:
        end = (
            await db.execute(
                select(func.max(AcademicTerm.end_date)).where(AcademicTerm.id.in_(terms))
            )
        ).scalar_one_or_none()
        if end is not None:
            return end
    year = await db.get(AcademicYear, plan.year_id)
    assert year is not None
    return year.end_date


async def exam_day(db: AsyncSession, plan: AssessmentPlan, on: date) -> date:
    """The day whose section lists the plan's marks and results go by: the plan's last day,
    or today while the exams are still running. A pupil who leaves after the exams keeps
    their results; one who joins after them isn't given any."""
    return min(await plan_end(db, plan), on)


async def exam_roster(
    db: AsyncSession, plan: AssessmentPlan, section: Section, on: date
) -> list[tuple[Student, Person, Enrolment]]:
    return await roster(db, section, await exam_day(db, plan, on))


def rules_for(cfg: ExamsSettings | None, cls: SchoolClass) -> engine.Rules:
    if cfg is None:
        return engine.Rules()
    return engine.Rules(
        best_of_five=cfg.best_of_five and cls.grade_level in cfg.best_of_five_grades,
        languages_in_five=cfg.best_of_five_languages,
        grace_marks=cfg.grace_max_marks if cfg.grace_marks else 0,
        grace_subjects=cfg.grace_max_subjects,
    )


async def compute(
    db: AsyncSession,
    plan: AssessmentPlan,
    sections: list[Section],
    on: date,
    only: uuid.UUID | None = None,
    cfg: ExamsSettings | None = None,
) -> dict[str, int]:
    """Works the results out from approved sheets and approved supplementary marks, for
    the pupils in each section on the plan's last day (exam_day). A result left from a
    pupil no longer in that list is removed. On published sections only one pupil's
    result may be worked out again, when a supplementary mark of theirs is approved;
    anything else waits until the results are unpublished."""
    if only is None:
        not_published(plan, "work the results out again", [s.id for s in sections])
    day = await exam_day(db, plan, on)
    comps = await components(db, plan.id)
    ecomps = [engine.Comp(c.code, c.kind, c.max_marks, c.weight) for c in comps]
    scale = await db.get(GradeScale, plan.scale_id)
    assert scale is not None
    cls = await db.get(SchoolClass, plan.class_id)
    assert cls is not None
    all_subjects = list((await db.execute(select(Subject))).scalars())
    codes = {s.id: s.code for s in all_subjects}
    languages = frozenset(s.code for s in all_subjects if s.kind == "language")
    rules = rules_for(cfg, cls)
    graced: list[dict[str, Any]] = []
    supp: dict[uuid.UUID, dict[str, tuple[Decimal | None, Decimal, bool]]] = {}
    for m in (
        await db.execute(
            select(SupplementaryMark).where(
                SupplementaryMark.plan_id == plan.id, SupplementaryMark.status == "approved"
            )
        )
    ).scalars():
        supp.setdefault(m.student_id, {})[m.subject] = (m.marks, m.max_marks, m.absent)
    counts: dict[str, int] = {}
    for section in sections:
        lines = await subject_lines(db, cls, section)
        people = await roster(db, section, day)
        chosen = await choices_of(db, [e.id for _, _, e in people])
        if only is None:
            await db.execute(
                delete(ExamResult).where(
                    ExamResult.plan_id == plan.id,
                    ExamResult.section_id == section.id,
                    ExamResult.published.is_(False),
                    ExamResult.student_id.not_in([st.id for st, _, _ in people] or [uuid7()]),
                )
            )
        sheets = {
            (s.component_id, s.subject_id): s
            for s in (
                await db.execute(
                    select(MarkSheet).where(
                        MarkSheet.section_id == section.id,
                        MarkSheet.component_id.in_([c.id for c in comps]),
                    )
                )
            ).scalars()
        }
        entries: dict[tuple[uuid.UUID, uuid.UUID], MarkEntry] = {}
        if sheets:
            for e in (
                await db.execute(
                    select(MarkEntry).where(
                        MarkEntry.sheet_id.in_(
                            [s.id for s in sheets.values() if s.status == "approved"]
                        )
                    )
                )
            ).scalars():
                entries[(e.sheet_id, e.student_id)] = e
        for st, _, en in people:
            if only is not None and st.id != only:
                continue
            subs = []
            all_marks: dict[str, dict[str, engine.Mark | None]] = {}
            mine = {ln.subject_id for ln in lines if takes(ln, en, chosen.get(en.id, set()))}
            for sub in sorted(mine, key=lambda x: codes.get(x, "?")):
                marks: dict[str, engine.Mark | None] = {}
                for c in comps:
                    sh = sheets.get((c.id, sub))
                    ent = entries.get((sh.id, st.id)) if sh and sh.status == "approved" else None
                    marks[c.code] = engine.Mark(ent.marks, ent.absent, ent.exempt) if ent else None
                all_marks[codes.get(sub, "?")] = marks
                subs.append(
                    engine.subject_result(
                        codes.get(sub, "?"),
                        ecomps,
                        marks,
                        plan.best_of,
                        scale.bands,
                        plan.pass_percent,
                        plan.pass_each_kind,
                    )
                )
            o = engine.settle(subs, scale.bands, plan.supplementary_max, rules, languages)
            pct, grade, result, missing = o.percent, o.grade, o.result, o.missing
            subject_rows: list[dict[str, Any]] = [
                {
                    "subject": s.subject,
                    "percent": str(s.percent) if s.percent is not None else None,
                    "grade": s.grade,
                    "passed": True if s.subject in o.grace else s.passed,
                    "parts": s.parts,
                    "missing": s.missing,
                    **({"exempt": True} if s.exempt else {}),
                    **({"left_out": True} if s.subject in o.left_out else {}),
                    **({"grace": o.grace[s.subject]} if s.subject in o.grace else {}),
                }
                for s in subs
            ]
            if o.grace:
                graced.append({"student_id": str(st.id), "grace": o.grace})
            outcomes = {
                subject: engine.with_supplementary(
                    ecomps,
                    all_marks.get(subject, {}),
                    m,
                    mx,
                    ab,
                    plan.best_of,
                    scale.bands,
                    plan.pass_percent,
                    plan.pass_each_kind,
                )
                for subject, (m, mx, ab) in supp.get(st.id, {}).items()
            }
            result = engine.after_supplementary(subject_rows, result, outcomes)
            row = {
                "subjects": subject_rows,
                "percent": pct,
                "grade": grade,
                "result": result,
                "missing": missing,
                "computed_at": datetime.now(UTC),
            }
            ins = insert(ExamResult).values(
                id=uuid7(),
                org_id=plan.org_id,
                school_id=plan.school_id,
                plan_id=plan.id,
                student_id=st.id,
                section_id=section.id,
                **row,
            )
            await db.execute(
                ins.on_conflict_do_update(
                    index_elements=["plan_id", "student_id"],
                    set_={**{k: ins.excluded[k] for k in row}, "section_id": section.id},
                )
            )
            counts[result] = counts.get(result, 0) + 1
    if graced:
        await audit(
            db,
            "exams.grace.given",
            target_type="assessment_plan",
            target_id=plan.id,
            school_id=plan.school_id,
            changes={
                "max_marks": rules.grace_marks,
                "max_subjects": rules.grace_subjects,
                "pupils": graced,
            },
        )
    return counts


async def class_sections(db: AsyncSession, plan: AssessmentPlan) -> list[Section]:
    return list(
        (
            await db.execute(
                select(Section).where(Section.class_id == plan.class_id).order_by(Section.name)
            )
        ).scalars()
    )


async def readiness(
    db: AsyncSession, plan: AssessmentPlan, sections: list[Section], on: date
) -> list[dict[str, Any]]:
    """For each section: the pupils due a result (those in it on the plan's last day), how
    many have none worked out yet, and how many are incomplete."""
    out = []
    for sec in sections:
        ids = {st.id for st, _, _ in await exam_roster(db, plan, sec, on)}
        rows = [
            r
            for r in (
                await db.execute(
                    select(ExamResult).where(
                        ExamResult.plan_id == plan.id, ExamResult.section_id == sec.id
                    )
                )
            ).scalars()
            if r.student_id in ids
        ]
        have = {r.student_id for r in rows}
        out.append(
            {
                "section_id": str(sec.id),
                "name": (sec.display_name or {}).get("en", sec.name),
                "pupils": len(ids),
                "not_worked_out": len(ids - have),
                "incomplete": sum(1 for r in rows if r.result == "incomplete"),
                "ready": not (ids - have) and all(r.result != "incomplete" for r in rows),
                "published": str(sec.id) in {str(x) for x in plan.published_sections or []},
            }
        )
    return out


async def publish(
    db: AsyncSession,
    plan: AssessmentPlan,
    actor_id: uuid.UUID | None,
    on: date,
    section_ids: list[uuid.UUID] | None = None,
) -> int:
    """Publishes every section of the class at once, or nothing: each pupil in each section
    on the plan's last day needs a worked-out, complete result. With section_ids only
    those sections are published (the rest later), and the choice is recorded. Results
    for pupils no longer in a section are never published."""
    every = await class_sections(db, plan)
    if section_ids is not None:
        wanted = {str(x) for x in section_ids}
        chosen = [sec for sec in every if str(sec.id) in wanted]
        if len(chosen) != len(wanted):
            raise NotFound(code="record.not_found")
    else:
        chosen = every
    shown = {str(x) for x in plan.published_sections or []}
    todo = [sec for sec in chosen if str(sec.id) not in shown]
    if not todo:
        raise Conflict("These results are already published", code="exams.already_published")
    report = await readiness(db, plan, todo, on)
    if all(r["not_worked_out"] == r["pupils"] for r in report):
        raise Conflict("Work out the results first", code="exams.no_results")
    short = [r for r in report if not r["ready"]]
    if short:
        raise Conflict(
            "Results aren't ready in every section",
            code="exams.incomplete",
            details={"incomplete": sum(r["incomplete"] for r in short), "sections": short},
        )
    n = 0
    for sec in todo:
        ids = [st.id for st, _, _ in await exam_roster(db, plan, sec, on)]
        if not ids:
            continue
        res = await db.execute(
            update(ExamResult)
            .where(
                ExamResult.plan_id == plan.id,
                ExamResult.section_id == sec.id,
                ExamResult.student_id.in_(ids),
            )
            .values(published=True)
        )
        n += res.rowcount or 0  # type: ignore[attr-defined]
    plan.published_sections = sorted(shown | {str(sec.id) for sec in todo})
    plan.published_at = plan.published_at or datetime.now(UTC)
    plan.updated_by = actor_id
    partial = len(plan.published_sections) < len(every)
    await emit(
        db,
        "exams.results.published",
        {
            "plan_id": str(plan.id),
            "school_id": str(plan.school_id),
            "section_ids": [str(sec.id) for sec in todo],
            "round": datetime.now(UTC).isoformat(),
        },
    )
    await audit(
        db,
        "exams.results.published",
        target_type="assessment_plan",
        target_id=plan.id,
        school_id=plan.school_id,
        changes={
            "results": n,
            "sections": [str(sec.id) for sec in todo],
            "chosen": section_ids is not None,
            "partial": partial,
        },
    )
    return n


async def unpublish(
    db: AsyncSession, plan: AssessmentPlan, reason: str, actor_id: uuid.UUID | None
) -> int:
    """Takes published results back, so marks can be corrected and worked out again.
    Families stop seeing them until they are published again."""
    if plan.published_at is None:
        raise Conflict("These results aren't published", code="exams.not_published")
    was = list(plan.published_sections or [])
    res = await db.execute(
        update(ExamResult)
        .where(ExamResult.plan_id == plan.id, ExamResult.published.is_(True))
        .values(published=False)
    )
    plan.published_at = None
    plan.published_sections = []
    plan.updated_by = actor_id
    n = res.rowcount or 0  # type: ignore[attr-defined]
    await emit(
        db,
        "exams.results.unpublished",
        {"plan_id": str(plan.id), "school_id": str(plan.school_id)},
    )
    await audit(
        db,
        "exams.results.unpublished",
        target_type="assessment_plan",
        target_id=plan.id,
        changes={"results": n, "reason": reason, "sections": was},
    )
    return n


def result_out(r: ExamResult) -> dict[str, Any]:
    grace = {s["subject"]: s["grace"] for s in r.subjects if s.get("grace")}
    return {
        "student_id": str(r.student_id),
        "section_id": str(r.section_id),
        "subjects": r.subjects,
        "percent": str(r.percent) if r.percent is not None else None,
        "grade": r.grade,
        "result": r.result,
        "missing": r.missing,
        "published": r.published,
        "grace": grace,
        "left_out": [s["subject"] for s in r.subjects if s.get("left_out")],
    }


# Report card and export -----------------------------------------------------------------


RESULT_TEXT = {
    "pass": "passed",
    "supplementary": "supplementary exam due",
    "supp_passed": "passed after supplementary",
    "fail": "not passed",
    "incomplete": "incomplete",
}


async def attendance_rules(
    db: AsyncSession, registry: Any, org_id: uuid.UUID, school_id: uuid.UUID
) -> "AttendanceSettings | None":
    from app.modules.platform import settings_store

    try:
        rules: AttendanceSettings = await settings_store.read(
            db, registry, org_id, school_id, "attendance"
        )
    except NotFound:  # attendance isn't part of this deployment
        return None
    return rules


def _subject_note(s: dict[str, Any]) -> str:
    if s.get("exempt"):
        return ""
    if s.get("left_out"):
        return "  (not counted: outside the best five)"
    if s.get("grace"):
        return f"  (passed with {s['grace']} grace marks)"
    sup = s.get("supplementary")
    if sup:
        return (
            f"  (supplementary {sup['percent']}%, passed)"
            if sup.get("passed")
            else f"  (supplementary {'absent' if sup.get('absent') else sup['percent'] + '%'})"
        )
    return "" if s.get("passed") else "  (not passed)"


async def report_card(
    db: AsyncSession,
    plan: AssessmentPlan,
    r: ExamResult,
    attendance: "AttendanceSettings | None" = None,
) -> bytes:
    """The pupil's report card. Attendance counts by the school's own attendance rules, up
    to the plan's last day (or today, while the exams still run)."""
    student = await db.get(Student, r.student_id)
    assert student is not None
    person = await db.get(Person, student.person_id)
    school = await db.get(School, student.school_id)
    section = await db.get(Section, r.section_id)
    assert person is not None
    assert school is not None
    assert section is not None
    year = await db.get(AcademicYear, plan.year_id)
    lines: list[tuple[str, int, bool]] = [
        (school.name.get("en", school.code), 16, True),
        (f"Report card: {plan.name}, {year.name if year else ''}", 13, True),
        (f"Name: {full_name(person)}    Admission no. {student.admission_number}", 11, False),
        (f"Class: {(section.display_name or {}).get('en', '')}", 11, False),
        ("", 6, False),
    ]
    for s in r.subjects:
        parts = ", ".join(f"{k} {v}" for k, v in (s.get("parts") or {}).items())
        score = (
            "Exempt"
            if s.get("exempt")
            else f"{s.get('percent') or '-'}%  grade {s.get('grade') or '-'}"
        )
        lines.append((f"{s['subject']}:  {score}{_subject_note(s)}   [{parts}]", 10, False))
    lines += [
        ("", 6, False),
        (
            f"Overall: {r.percent or '-'}%   grade {r.grade or '-'}   "
            f"result {RESULT_TEXT.get(r.result, r.result)}",
            12,
            True,
        ),
    ]
    try:
        from app.modules.attendance import summary
        from app.modules.attendance.settings import AttendanceSettings

        if year is not None:
            upto = await exam_day(db, plan, today())
            rules = attendance or AttendanceSettings()
            t = (await summary.tallies(db, year, upto, rules, [student.id])).get(student.id)
            if t is not None and t.teaching_days:
                lines.append(
                    (
                        f"Attendance: {t.present} of {t.teaching_days} days ({t.percent()}%)",
                        10,
                        False,
                    )
                )
    except ImportError:  # pragma: no cover
        pass
    hpc = (
        await db.execute(
            select(HpcEntry).where(
                HpcEntry.student_id == student.id, HpcEntry.year_id == plan.year_id
            )
        )
    ).scalars()
    hp = list(hpc)
    if hp:
        lines.append(("Holistic progress", 11, True))
        for h in hp:
            lines.append(
                (
                    f"Term {h.term} {h.goal.replace('_', ' ')} ({h.source}): {h.level}"
                    f"{' - ' + h.note if h.note else ''}",
                    9,
                    False,
                )
            )
    if r.remark:
        lines.append((f"Remark: {r.remark}", 10, False))
    lines.append(("Computer-generated report card.", 8, False))
    return text_pdf(
        lines, title=f"Report card {full_name(person)}", logo=await logo_image(db, school)
    )


async def export_csv(db: AsyncSession, plan: AssessmentPlan, board: str) -> str:
    header, rows = await export_table(db, plan, board)
    return to_csv(header, rows)


async def export_table(
    db: AsyncSession, plan: AssessmentPlan, board: str
) -> tuple[list[str], list[list[Any]]]:
    comps = await components(db, plan.id)
    results = (
        await db.execute(
            select(ExamResult, Student, Person, Enrolment)
            .join(Student, Student.id == ExamResult.student_id)
            .join(Person, Person.id == Student.person_id)
            .join(
                Enrolment,
                (Enrolment.student_id == Student.id) & (Enrolment.year_id == plan.year_id),
            )
            .where(ExamResult.plan_id == plan.id)
            .order_by(Enrolment.roll_number.nulls_last(), Person.first_name, Student.id)
        )
    ).all()
    board_codes = {
        s.code: (s.board_code or s.code) for s in (await db.execute(select(Subject))).scalars()
    }
    header = [
        "Board",
        "Roll no.",
        "Board reference",
        "Student",
        "Subject code",
        *[c.code for c in comps],
        "Percent",
        "Grade",
        "Result",
    ]
    rows = []
    for r, _st, p, e in results:
        for s in r.subjects:
            parts = s.get("parts") or {}
            rows.append(
                [
                    board.upper(),
                    e.roll_number or "",
                    e.board_reference or "",
                    full_name(p).upper(),
                    board_codes.get(s["subject"], s["subject"]),
                    *[parts.get(c.code, "") or "" for c in comps],
                    s.get("percent") or "",
                    "Exempt" if s.get("exempt") else s.get("grade") or "",
                    r.result,
                ]
            )
    return header, rows


# Progress card --------------------------------------------------------------------------


async def put_hpc(
    db: AsyncSession,
    student: Student,
    year_id: uuid.UUID,
    term: int,
    goal: str,
    source: str,
    level: str,
    note: str | None,
    actor_id: uuid.UUID | None,
) -> None:
    if goal not in GOALS or source not in SOURCES or level not in LEVELS:
        raise ValidationFailed("Unknown goal, source or level", code="exams.hpc")
    ins = insert(HpcEntry).values(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        year_id=year_id,
        term=term,
        goal=goal,
        source=source,
        level=level,
        note=note,
        author_id=actor_id,
        created_by=actor_id,
    )
    old = (
        await db.execute(
            select(HpcEntry).where(
                HpcEntry.student_id == student.id,
                HpcEntry.year_id == year_id,
                HpcEntry.term == term,
                HpcEntry.goal == goal,
                HpcEntry.source == source,
            )
        )
    ).scalar_one_or_none()
    was = {"level": old.level, "note": old.note} if old else None
    await db.execute(
        ins.on_conflict_do_update(
            index_elements=["student_id", "year_id", "term", "goal", "source"],
            set_={"level": level, "note": note, "author_id": actor_id, "updated_by": actor_id},
        )
    )
    await audit(
        db,
        "exams.hpc.saved",
        target_type="student",
        target_id=student.id,
        school_id=student.school_id,
        changes={
            "year_id": str(year_id),
            "term": term,
            "goal": goal,
            "source": source,
            "from": was,
            "to": {"level": level, "note": note},
        },
    )


async def hpc_of(
    db: AsyncSession, student_id: uuid.UUID, year_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(HpcEntry)
            .where(HpcEntry.student_id == student_id, HpcEntry.year_id == year_id)
            .order_by(HpcEntry.term, HpcEntry.goal, HpcEntry.source)
        )
    ).scalars()
    return [
        {"term": h.term, "goal": h.goal, "source": h.source, "level": h.level, "note": h.note}
        for h in rows
    ]
