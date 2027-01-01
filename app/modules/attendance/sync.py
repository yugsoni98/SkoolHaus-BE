"""Offline marking. A phone downloads its sections and recent registers, marks without a
connection, and sends the sheets back later. Each sheet is saved on the version it was read
at; a sheet whose register changed meanwhile comes back as a conflict with the latest copy,
so the teacher checks it rather than one quietly overwriting the other."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import AppError
from app.modules.academic.models import AcademicYear, Section
from app.modules.attendance import sheet
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attendance.settings import AttendanceSettings
from app.modules.people.students import full_name

DAYS_BACK = 7


async def pull(db: AsyncSession, sections: list[Section], since: datetime | None) -> dict[str, Any]:
    now = datetime.now(UTC)
    today = sheet.today()
    out_sections = []
    for sec in sections:
        people = await sheet.roster(db, sec, today)
        out_sections.append(
            {
                "section_id": str(sec.id),
                "name": (sec.display_name or {}).get("en"),
                "students": [
                    {
                        "student_id": str(s.id),
                        "name": full_name(p),
                        "roll_number": e.roll_number,
                    }
                    for s, p, e in people
                ],
            }
        )
    stmt = select(AttendanceSession).where(
        AttendanceSession.section_id.in_([s.id for s in sections]),
        AttendanceSession.on_date >= today - timedelta(days=DAYS_BACK),
    )
    if since is not None:
        stmt = stmt.where(AttendanceSession.updated_at > since)
    sessions = (await db.execute(stmt)).scalars().all()
    marks: dict[uuid.UUID, list[AttendanceMark]] = {s.id: [] for s in sessions}
    if sessions:
        for m in (
            await db.execute(
                select(AttendanceMark).where(AttendanceMark.session_id.in_(list(marks)))
            )
        ).scalars():
            marks[m.session_id].append(m)
    return {
        "cursor": now.isoformat(),
        "sections": out_sections,
        "registers": [
            {
                "section_id": str(s.section_id),
                "date": s.on_date.isoformat(),
                "period": s.period,
                "version": s.version,
                "voided": s.voided_at is not None,
                "marks": {str(m.student_id): m.mark for m in marks[s.id]},
            }
            for s in sessions
        ],
    }


async def push(
    db: AsyncSession,
    items: list[dict[str, Any]],
    load: Any,
    settings_for: Any,
    actor_id: uuid.UUID | None,
    can_edit_late: Any,
) -> list[dict[str, Any]]:
    """Each item: client_id, section_id, date, period, version, marks. Saved one by one,
    each in its own savepoint, so one bad sheet doesn't undo the rest."""
    results = []
    for it in items:
        cid = it["client_id"]
        try:
            section, year = await load(it["section_id"])
        except AppError:
            results.append({"client_id": cid, "status": "error", "code": "record.not_found"})
            continue
        s: AttendanceSettings = await settings_for(section.school_id)
        try:
            async with db.begin_nested():
                saved = await sheet.save(
                    db,
                    section,
                    year,
                    it["date"],
                    it["period"],
                    it["marks"],
                    it["version"],
                    None,
                    s,
                    actor_id,
                    can_edit_late(section),
                    source="sync",
                )
            results.append({"client_id": cid, "status": "saved", "version": saved["version"]})
        except AppError as e:
            entry: dict[str, Any] = {"client_id": cid, "status": "error", "code": e.code}
            if e.code == "attendance.stale":
                entry["status"] = "conflict"
                entry["latest"] = await sheet.read(
                    db, section, year, it["date"], it["period"], s, can_edit_late(section)
                )
            results.append(entry)
    return results


__all__ = ["AcademicYear", "date", "pull", "push"]
