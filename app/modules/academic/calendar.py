"""The school calendar and the one answer per date: is this a working day, and for whom.

Order of precedence for a date: the school's week rule, then vacations and holidays, then
working-day overrides. Exam windows and events don't change whether it is a working day.
"""

import csv
import io
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import NotFound, ValidationFailed
from app.modules.academic.models import AcademicTerm, AcademicYear, CalendarEntry
from app.modules.academic.years import require_open
from app.modules.audit.writer import audit
from app.modules.platform.models import School

KINDS = ("holiday", "vacation", "working_day", "exam_window", "event")
OFF_KINDS = ("holiday", "vacation")
MAX_RANGE_DAYS = 400

# Fixed-date national days a school can accept as yearly entries.
NATIONAL_DAYS = (
    ((1, 26), {"en": "Republic Day", "hi": "गणतंत्र दिवस"}),
    ((8, 15), {"en": "Independence Day", "hi": "स्वतंत्रता दिवस"}),
    ((10, 2), {"en": "Gandhi Jayanti", "hi": "गांधी जयंती"}),
)


@dataclass(frozen=True)
class Target:
    class_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None


async def target_for(
    db: AsyncSession, class_id: uuid.UUID | None, section_id: uuid.UUID | None
) -> Target:
    """A section implies its class."""
    if section_id is not None:
        from app.modules.academic.models import Section

        section = await db.get(Section, section_id)
        if section is None:
            raise NotFound(code="academic.section_not_found")
        class_id = section.class_id
    return Target(class_id=class_id, section_id=section_id)


def applies(entry: CalendarEntry, target: Target) -> bool:
    if not entry.class_ids and not entry.section_ids:
        return True
    if target.section_id is not None and str(target.section_id) in entry.section_ids:
        return True
    return target.class_id is not None and str(target.class_id) in entry.class_ids


def nth_weekday_of_month(d: date) -> int:
    return (d.day - 1) // 7 + 1


def week_rule(school: School, d: date) -> tuple[bool, str | None]:
    if d.weekday() not in (school.working_days or []):
        return False, "weekly_off"
    if d.weekday() == 5 and nth_weekday_of_month(d) in (school.saturdays_off or []):
        return False, "saturday_off"
    return True, None


async def entries_between(
    db: AsyncSession, year_id: uuid.UUID, start: date, end: date
) -> list[CalendarEntry]:
    rows = await db.execute(
        select(CalendarEntry)
        .where(
            CalendarEntry.year_id == year_id,
            CalendarEntry.start_date <= end,
            CalendarEntry.end_date >= start,
        )
        .order_by(CalendarEntry.start_date)
    )
    return list(rows.scalars())


async def days(
    db: AsyncSession, year: AcademicYear, start: date, end: date, target: Target
) -> list[dict[str, Any]]:
    if end < start or (end - start).days > MAX_RANGE_DAYS:
        raise ValidationFailed(f"Ask for at most {MAX_RANGE_DAYS} days", code="calendar.range")
    school = await db.get(School, year.school_id)
    assert school is not None
    entries = await entries_between(db, year.id, start, end)
    terms = list(
        (await db.execute(select(AcademicTerm).where(AcademicTerm.year_id == year.id))).scalars()
    )
    out = []
    d = start
    while d <= end:
        if d < year.start_date or d > year.end_date:
            out.append(
                {
                    "date": d.isoformat(),
                    "working": False,
                    "reason": "outside_year",
                    "term_id": None,
                    "entries": [],
                }
            )
            d += timedelta(days=1)
            continue
        working, reason = week_rule(school, d)
        todays = [e for e in entries if e.start_date <= d <= e.end_date and applies(e, target)]
        off = next((e for e in todays if e.kind in OFF_KINDS), None)
        if off is not None:
            working, reason = False, off.kind
        if any(e.kind == "working_day" for e in todays):
            working, reason = True, "working_day"
        term = next((t for t in terms if t.start_date <= d <= t.end_date), None)
        out.append(
            {
                "date": d.isoformat(),
                "working": working,
                "reason": reason,
                "term_id": str(term.id) if term else None,
                "entries": [{"id": str(e.id), "kind": e.kind, "title": e.title} for e in todays],
            }
        )
        d += timedelta(days=1)
    return out


async def is_working_day(db: AsyncSession, year: AcademicYear, d: date, target: Target) -> bool:
    return bool((await days(db, year, d, d, target))[0]["working"])


def _check_inside(year: AcademicYear, start: date, end: date) -> None:
    if end < start:
        raise ValidationFailed("The entry must end on or after its start", code="calendar.dates")
    if start < year.start_date or end > year.end_date:
        raise ValidationFailed("The entry must fall inside the year", code="calendar.outside")


async def add_entry(
    db: AsyncSession, year: AcademicYear, values: dict[str, Any], actor_id: uuid.UUID | None
) -> CalendarEntry:
    require_open(year)
    _check_inside(year, values["start_date"], values["end_date"])
    entry = CalendarEntry(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        created_by=actor_id,
        **values,
    )
    db.add(entry)
    await db.flush()
    await _changed(db, year, "academic.calendar.entry_created", entry, values)
    return entry


async def _changed(
    db: AsyncSession, year: AcademicYear, action: str, entry: CalendarEntry, changes: dict[str, Any]
) -> None:
    await emit(
        db, "academic.calendar.changed", {"year_id": str(year.id), "school_id": str(year.school_id)}
    )
    await audit(
        db,
        action,
        target_type="calendar_entry",
        target_id=entry.id,
        changes={k: str(v) if isinstance(v, date) else v for k, v in changes.items()},
    )


async def get_entry(db: AsyncSession, entry_id: uuid.UUID) -> CalendarEntry:
    entry = await db.get(CalendarEntry, entry_id)
    if entry is None:
        raise NotFound(code="calendar.entry_not_found")
    return entry


async def change_entry(
    db: AsyncSession, year: AcademicYear, entry: CalendarEntry, changes: dict[str, Any]
) -> CalendarEntry:
    require_open(year)
    _check_inside(
        year, changes.get("start_date", entry.start_date), changes.get("end_date", entry.end_date)
    )
    for k, v in changes.items():
        setattr(entry, k, v)
    await db.flush()
    await _changed(db, year, "academic.calendar.entry_changed", entry, changes)
    return entry


async def delete_entry(db: AsyncSession, year: AcademicYear, entry: CalendarEntry) -> None:
    require_open(year)
    await db.delete(entry)
    await db.flush()
    await _changed(
        db,
        year,
        "academic.calendar.entry_deleted",
        entry,
        {"title": entry.title, "start_date": entry.start_date},
    )


async def suggestions(db: AsyncSession, year: AcademicYear) -> list[dict[str, Any]]:
    """National days inside the year that the school hasn't added yet."""
    have = {
        (e.start_date, e.kind)
        for e in await entries_between(db, year.id, year.start_date, year.end_date)
    }
    out = []
    for y in range(year.start_date.year, year.end_date.year + 1):
        for (m, d), title in NATIONAL_DAYS:
            day = date(y, m, d)
            if year.start_date <= day <= year.end_date and (day, "holiday") not in have:
                out.append(
                    {
                        "kind": "holiday",
                        "title": title,
                        "start_date": day.isoformat(),
                        "end_date": day.isoformat(),
                        "repeats_yearly": True,
                    }
                )
    return out


IMPORT_COLUMNS = ("start_date", "end_date", "kind", "title_en", "title_hi")


def parse_import(
    text: str, year: AcademicYear
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rows from a CSV with a header line. Returns (good rows, errors by line)."""
    if len(text) > 200_000:
        raise ValidationFailed(
            "The file is too large; send at most 200 KB", code="calendar.import_size"
        )
    reader = csv.DictReader(io.StringIO(text.strip()))
    if reader.fieldnames is None or not {"start_date", "kind", "title_en"} <= set(
        reader.fieldnames
    ):
        raise ValidationFailed(
            "The first line must name the columns start_date, end_date, "
            "kind, title_en and optionally title_hi",
            code="calendar.import_header",
        )
    good, errors = [], []
    for line, row in enumerate(reader, start=2):
        problems = []
        try:
            start = date.fromisoformat((row.get("start_date") or "").strip())
            end = date.fromisoformat((row.get("end_date") or "").strip() or start.isoformat())
        except ValueError:
            errors.append({"line": line, "problems": ["dates must look like 2026-10-20"]})
            continue
        kind = (row.get("kind") or "").strip().lower()
        if kind not in KINDS:
            problems.append(f"kind must be one of {', '.join(KINDS)}")
        title_en = (row.get("title_en") or "").strip()
        if not title_en:
            problems.append("title_en is required")
        if end < start:
            problems.append("end_date is before start_date")
        if start < year.start_date or end > year.end_date:
            problems.append("dates fall outside the year")
        if problems:
            errors.append({"line": line, "problems": problems})
            continue
        title = {"en": title_en[:120]}
        if (row.get("title_hi") or "").strip():
            title["hi"] = row["title_hi"].strip()[:120]
        good.append({"kind": kind, "title": title, "start_date": start, "end_date": end})
    return good, errors
