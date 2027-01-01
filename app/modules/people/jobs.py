"""People work that can run as a background job for a large school: the student import
(check and save), the APAAR ID import, and the students, UDISE+ and APAAR files.

Each kind does exactly what its route does in the request, and its result has the same
shape; a file goes to the files storage and the starter downloads it from GET /jobs/{id}.
The route has already checked access; the job checks it again as the starter, with their
permissions as they are when it runs.
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import sheets
from app.core.http.errors import Forbidden, NotFound
from app.core.jobs.files import file_result, read_upload
from app.core.jobs.models import Job
from app.core.jobs.service import Progress, job_kind
from app.modules.academic.models import AcademicYear
from app.modules.access.actor import Actor
from app.modules.access.job_actor import acting_as
from app.modules.audit.writer import audit
from app.modules.people import importer, privacy, sheet_export, udise, visibility
from app.modules.people.settings import PeopleSettings

IMPORT = "people.students.import"
APAAR_IMPORT = "people.apaar.import"
EXPORT_STUDENTS = "people.students.export"
EXPORT_UDISE = "people.udise.export"
EXPORT_APAAR = "people.apaar.export"
G_R = "people.guardian.read"


async def _year(db: AsyncSession, year_id: Any) -> AcademicYear:
    year = await db.get(AcademicYear, uuid.UUID(str(year_id)))
    if year is None:
        raise NotFound(code="record.not_found")
    return year


def sheet_text(raw: bytes) -> str:
    if sheets.is_xlsx(raw):
        return sheets.to_csv_text(sheets.read_rows(raw))
    return raw.decode("utf-8-sig", errors="replace")


async def student_import(
    db: AsyncSession,
    year: AcademicYear,
    raw: bytes,
    check_only: bool,
    settings: PeopleSettings,
    account_id: uuid.UUID,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """Every row is checked; with check_only false every row is saved or none."""
    good, errors = await importer.check(db, year, sheet_text(raw))
    if progress is not None:
        await progress(25)
    counts = {
        "to_add": sum(1 for r in good if r["mode"] == "add"),
        "to_update": sum(1 for r in good if r["mode"] == "update"),
    }
    if errors or check_only:
        return {
            "saved": 0,
            "valid_rows": len(good),
            **counts,
            "errors": errors[:200],
            "error_count": len(errors),
        }
    done = await importer.save(db, year, good, settings, account_id, progress)
    return {"valid_rows": len(good), **counts, **done, "errors": [], "error_count": 0}


async def students_file(
    db: AsyncSession,
    actor: Actor,
    year: AcademicYear,
    section_id: uuid.UUID | None,
    fmt: str,
) -> tuple[bytes, str, str, int]:
    """The year's students in the import's columns, audited as a download."""
    if section_id is None:
        await visibility.require_school(actor, "people.export", year.school_id)
    header, rows = await sheet_export.students_table(
        db,
        actor,
        year,
        section_id,
        with_social=actor.has("people.student.read_social"),
        with_family=actor.has(G_R),
        with_phones=actor.has(G_R),
    )
    await audit(
        db,
        "people.students.exported",
        target_type="academic_year",
        target_id=year.id,
        changes={"rows": len(rows), "format": fmt, "section": str(section_id or "")},
    )
    data, name, media = sheets.file_bytes(header, rows, f"students-{year.name}", fmt, "Students")
    return data, name, media, len(rows)


async def check_udise(actor: Actor, year: AcademicYear, include_aadhaar: bool) -> None:
    await visibility.require_school(actor, "people.export", year.school_id)
    if include_aadhaar:
        if not actor.has("people.student.read_identity"):
            raise Forbidden(details={"missing": ["people.student.read_identity"]})
        await visibility.require_school(actor, "people.student.read_identity", year.school_id)


async def udise_file(
    db: AsyncSession, year: AcademicYear, include_aadhaar: bool
) -> tuple[bytes, str, int]:
    data, count = await udise.build(db, year, include_aadhaar)
    await audit(
        db,
        "people.export.udise",
        target_type="academic_year",
        target_id=year.id,
        changes={"rows": count, "aadhaar": include_aadhaar},
        sensitive=frozenset({"identity"}) if include_aadhaar else frozenset(),
    )
    return data, f"udise-students-{year.name}.csv", count


async def apaar_file(db: AsyncSession, year: AcademicYear, fmt: str) -> tuple[bytes, str, str, int]:
    rows = await privacy.apaar_table(db, year.school_id, year.id)
    await audit(
        db,
        "people.export.apaar",
        target_type="academic_year",
        target_id=year.id,
        changes={"rows": len(rows), "format": fmt},
    )
    data, name, media = sheets.file_bytes(
        list(privacy.APAAR_COLUMNS), rows, f"apaar-{year.name}", fmt, "APAAR"
    )
    return data, name, media, len(rows)


@job_kind(IMPORT)
async def run_import(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    year = await _year(db, p["year_id"])
    async with acting_as(db, job) as actor:
        await visibility.require_school(actor, "people.import", year.school_id)
        await visibility.require_school(actor, "people.student.manage", year.school_id)
        raw = await read_upload(db, job)
        await progress(20)
        return await student_import(
            db,
            year,
            raw,
            bool(p["check_only"]),
            PeopleSettings.model_validate(p["settings"]),
            job.account_id,
            progress,
        )


@job_kind(APAAR_IMPORT)
async def run_apaar_import(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    school_id = uuid.UUID(p["school_id"])
    async with acting_as(db, job) as actor:
        await visibility.require_school(actor, "people.student.manage", school_id)
        rows = sheets.read_rows(await read_upload(db, job))
        return await privacy.apaar_import(db, school_id, rows, save=not p["check_only"])


@job_kind(EXPORT_STUDENTS)
async def run_students_export(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    year = await _year(db, p["year_id"])
    section = uuid.UUID(p["section_id"]) if p.get("section_id") else None
    async with acting_as(db, job) as actor:
        data, name, media, n = await students_file(db, actor, year, section, p["format"])
    return await file_result(db, job, data, name, media, rows=n)


@job_kind(EXPORT_UDISE)
async def run_udise_export(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    year = await _year(db, p["year_id"])
    async with acting_as(db, job) as actor:
        await check_udise(actor, year, bool(p["include_aadhaar"]))
        data, name, n = await udise_file(db, year, bool(p["include_aadhaar"]))
    return await file_result(db, job, data, name, "text/csv", rows=n)


@job_kind(EXPORT_APAAR)
async def run_apaar_export(db: AsyncSession, job: Job, progress: Progress) -> dict[str, Any]:
    p = job.params
    year = await _year(db, p["year_id"])
    async with acting_as(db, job) as actor:
        await visibility.require_school(actor, "people.export", year.school_id)
        data, name, media, n = await apaar_file(db, year, p["format"])
    return await file_result(db, job, data, name, media, rows=n)
