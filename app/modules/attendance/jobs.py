"""Attendance work as background jobs: the month register file for a section and filling
days attended on every enrolment for the UDISE+ export."""

import calendar
import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import sheets
from app.core.http.errors import NotFound
from app.core.jobs.files import file_result
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic.models import AcademicYear, Section
from app.modules.access.job_actor import acting_as
from app.modules.attendance import summary
from app.modules.attendance.settings import AttendanceSettings
from app.modules.audit.writer import audit, audit_download

REGISTER = "attendance.register"
UDISE_DAYS = "attendance.udise_days"
READ, REPORT = "attendance.read", "attendance.report.read"


async def register_file(
    db: AsyncSession, section: Section, y: int, m: int, fmt: str, s: AttendanceSettings
) -> tuple[bytes, str, str, int]:
    """The month's register, a row per pupil and a column per day, audited as a download."""
    header, rows = await summary.month_grid(db, section, y, m, s)
    await audit_download(
        db,
        "attendance.register",
        fmt=fmt,
        target_type="section",
        target_id=section.id,
        rows=len(rows),
        school_id=section.school_id,
        month=f"{y:04d}-{m:02d}",
    )
    name = f"register-{section.name}-{calendar.month_abbr[m]}-{y}"
    data, filename, media = sheets.file_bytes(
        header, rows, name, fmt, f"{calendar.month_abbr[m]} {y}"
    )
    return data, filename, media, len(rows)


async def fill_udise_days(
    db: AsyncSession, year: AcademicYear, s: AttendanceSettings, day: date
) -> dict[str, Any]:
    n = await summary.fill_udise_days(db, year, s, day)
    await audit(
        db,
        "attendance.udise_days.filled",
        target_type="academic_year",
        target_id=year.id,
        school_id=year.school_id,
        changes={"as_of": day.isoformat(), "students": n},
    )
    return {"students": n}


@job_kind(REGISTER)
async def register(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    section = await db.get(Section, uuid.UUID(p["section_id"]))
    async with acting_as(db, job) as actor:
        if section is None or not actor.scope_for(READ).covers_section(
            section.school_id, section.id
        ):
            raise NotFound(code="record.not_found")
        y, m = int(p["month"][:4]), int(p["month"][5:])
        s = AttendanceSettings.model_validate(p["settings"])
        data, name, media, n = await register_file(db, section, y, m, p["format"], s)
    return await file_result(db, job, data, name, media, rows=n)


@job_kind(UDISE_DAYS)
async def udise_days(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    year = await db.get(AcademicYear, uuid.UUID(p["year_id"]))
    async with acting_as(db, job) as actor:
        if year is None or not actor.scope_for(REPORT).covers_school(year.school_id):
            raise NotFound(code="record.not_found")
        s = AttendanceSettings.model_validate(p["settings"])
        return await fill_udise_days(db, year, s, date.fromisoformat(p["as_of"]))
