"""Exam work as background jobs: working out results for a whole class, publishing them,
the board file and a section's report cards in one zip."""

import io
import re
import uuid
import zipfile
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import sheets
from app.core.http.errors import Conflict, NotFound
from app.core.jobs.files import file_result
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic.models import Section
from app.modules.access.actor import Actor
from app.modules.access.job_actor import acting_as
from app.modules.audit.writer import audit_download
from app.modules.exams import service
from app.modules.exams.models import AssessmentPlan, ExamResult
from app.modules.exams.settings import ExamsSettings
from app.modules.people.models import Student

if TYPE_CHECKING:
    from app.modules.attendance.settings import AttendanceSettings

COMPUTE = "exams.compute"


@job_kind(COMPUTE)
async def compute(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    plan = await db.get(AssessmentPlan, uuid.UUID(job.params["plan_id"]))
    ids = [uuid.UUID(s) for s in job.params["section_ids"]]
    sections = list((await db.execute(select(Section).where(Section.id.in_(ids)))).scalars())
    if plan is None or not sections:
        raise NotFound(code="record.not_found")
    cfg = ExamsSettings.model_validate(job.params.get("settings") or {})
    return {
        "counts": await service.compute(
            db, plan, sections, date.fromisoformat(job.params["on"]), cfg=cfg
        )
    }


PUBLISH = "exams.publish"
EXPORT = "exams.export"
REPORT_CARDS = "exams.report_cards"
READ, PUBLISH_CODE = "exams.read", "exams.results.publish"


async def _plan(db: AsyncSession, raw: Any, actor: Actor, code: str) -> AssessmentPlan:
    plan = await db.get(AssessmentPlan, uuid.UUID(str(raw)))
    if plan is None or not actor.scope_for(code).touches_school(plan.school_id):
        raise NotFound(code="record.not_found")
    return plan


async def board_file(
    db: AsyncSession, plan: AssessmentPlan, board: str, fmt: str
) -> tuple[bytes, str, str, int]:
    """The marks in the board's columns, audited as a download."""
    header, rows = await service.export_table(db, plan, board)
    await audit_download(
        db,
        "exams.board_export",
        fmt=fmt,
        target_type="assessment_plan",
        target_id=plan.id,
        rows=len(rows),
        school_id=plan.school_id,
        board=board,
    )
    data, name, media = sheets.file_bytes(header, rows, f"marks-{board}", fmt, board.upper())
    return data, name, media, len(rows)


async def report_cards_zip(
    db: AsyncSession,
    plan: AssessmentPlan,
    section: Section,
    attendance: "AttendanceSettings | None",
    progress: Progress | None = None,
) -> tuple[bytes, str, int]:
    """Every report card of one section, a PDF per pupil named by admission number, in one
    zip. Audited once for the section, as a download."""
    results = list(
        (
            await db.execute(
                select(ExamResult)
                .where(ExamResult.plan_id == plan.id, ExamResult.section_id == section.id)
                .order_by(ExamResult.student_id)
            )
        ).scalars()
    )
    if not results:
        raise Conflict("Work out the results first", code="exams.no_results")
    numbers = dict(
        (
            await db.execute(
                select(Student.id, Student.admission_number).where(
                    Student.id.in_([r.student_id for r in results])
                )
            )
        ).all()
    )
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, r in enumerate(results, start=1):
            base = re.sub(r"[^A-Za-z0-9-]+", "-", str(numbers.get(r.student_id) or r.student_id))
            name = base.strip("-") or str(r.student_id)
            while name in used:
                name += "-2"
            used.add(name)
            z.writestr(f"{name}.pdf", await service.report_card(db, plan, r, attendance))
            if progress is not None and i % 10 == 0:
                await progress(5 + 90 * i // len(results))
    await audit_download(
        db,
        "exams.report_cards",
        fmt="zip",
        target_type="section",
        target_id=section.id,
        rows=len(results),
        school_id=plan.school_id,
        plan_id=plan.id,
    )
    label = re.sub(r"[^A-Za-z0-9-]+", "-", (section.display_name or {}).get("en") or section.name)
    return buf.getvalue(), f"report-cards-{label.strip('-')}.zip", len(results)


@job_kind(PUBLISH)
async def publish(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    async with acting_as(db, job) as actor:
        plan = await _plan(db, p["plan_id"], actor, PUBLISH_CODE)
        if not actor.scope_for(PUBLISH_CODE).covers_school(plan.school_id):
            raise NotFound(code="record.not_found")
        ids = [uuid.UUID(s) for s in p["section_ids"]] if p.get("section_ids") else None
        n = await service.publish(db, plan, job.account_id, date.fromisoformat(p["on"]), ids)
    return {"published": n}


@job_kind(EXPORT)
async def export(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    async with acting_as(db, job) as actor:
        plan = await _plan(db, p["plan_id"], actor, PUBLISH_CODE)
        data, name, media, n = await board_file(db, plan, p["board"], p["format"])
    return await file_result(db, job, data, name, media, rows=n)


@job_kind(REPORT_CARDS)
async def report_cards(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    from app.modules.attendance.settings import AttendanceSettings

    p = job.params
    async with acting_as(db, job) as actor:
        plan = await _plan(db, p["plan_id"], actor, READ)
        section = await db.get(Section, uuid.UUID(p["section_id"]))
        if section is None or not actor.scope_for(READ).covers_section(plan.school_id, section.id):
            raise NotFound(code="record.not_found")
        att = p.get("attendance")
        rules = AttendanceSettings.model_validate(att) if att is not None else None
        data, name, n = await report_cards_zip(db, plan, section, rules, progress)
    return await file_result(db, job, data, name, "application/zip", cards=n)
