"""Academic years and terms: presets per board, a status that only moves forward."""

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import AcademicTerm, AcademicYear
from app.modules.audit.writer import audit
from app.modules.platform.models import School

APRIL_BOARDS = ("cbse", "cisce", "ib", "cambridge", "nios", "other")


@dataclass(frozen=True)
class YearPreset:
    start: tuple[int, int]  # month, day
    end: tuple[int, int]
    terms: tuple[tuple[str, tuple[int, int], tuple[int, int]], ...]


PRESETS = {
    "april": YearPreset(
        (4, 1), (3, 31), (("Term 1", (4, 1), (9, 30)), ("Term 2", (10, 1), (3, 31)))
    ),
    "june": YearPreset(
        (6, 1), (4, 30), (("Term 1", (6, 1), (10, 31)), ("Term 2", (11, 1), (4, 30)))
    ),
}


def preset_for(board: str | None) -> YearPreset:
    return PRESETS["june" if board == "state" else "april"]


def _on(year: int, md: tuple[int, int], start_month: int) -> date:
    month, day = md
    return date(year + (1 if month < start_month else 0), month, day)


def year_name(start: date, end: date) -> str:
    return f"{start.year}-{str(end.year)[2:]}" if end.year != start.year else str(start.year)


def months_between(a: date, b: date) -> float:
    return (b - a).days / 30.44


async def school_board(db: AsyncSession, school_id: uuid.UUID) -> str | None:
    school = await db.get(School, school_id)
    if school is None:
        raise NotFound(code="platform.school_not_found")
    boards = [a.get("board") for a in school.board_affiliations or []]
    return boards[0] if boards else None


def _check_dates(start: date, end: date) -> None:
    if end <= start:
        raise ValidationFailed("The year must end after it starts", code="academic.year_dates")
    if not 6 <= months_between(start, end + timedelta(days=1)) <= 15:
        raise ValidationFailed("A year runs 6 to 15 months", code="academic.year_length")


async def create_year(
    db: AsyncSession,
    school_id: uuid.UUID,
    *,
    start: date | None,
    end: date | None,
    name: str | None,
    board: str | None,
    with_terms: bool,
    early_start_reason: str | None,
    actor_id: uuid.UUID | None,
) -> AcademicYear:
    board = board or await school_board(db, school_id)
    preset = preset_for(board)
    if start is None:
        today = school_today()
        y = today.year if (today.month, today.day) < preset.start else today.year + 1
        start = date(y, *preset.start)
    if end is None:
        end = _on(start.year, preset.end, preset.start[0])
    _check_dates(start, end)
    if board == "cbse" and start.month < 4 and not early_start_reason:
        raise ValidationFailed(
            "CBSE years start on April 1; give a reason to start earlier",
            code="academic.early_start",
        )
    school = await db.get(School, school_id)
    if school is None:
        raise NotFound(code="record.not_found")
    year = AcademicYear(
        id=uuid7(),
        org_id=school.org_id,
        school_id=school_id,
        name=name or year_name(start, end),
        start_date=start,
        end_date=end,
        status="planning",
        board=board,
        created_by=actor_id,
    )
    db.add(year)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "This year overlaps another year of the school, or its name is taken",
            code="academic.year_overlap",
        ) from exc
    if with_terms:
        for i, (label, s, e) in enumerate(preset.terms, start=1):
            ts, te = _on(start.year, s, preset.start[0]), _on(start.year, e, preset.start[0])
            ts, te = max(ts, start), min(te, end)
            if ts <= te:
                db.add(
                    AcademicTerm(
                        id=uuid7(),
                        org_id=year.org_id,
                        school_id=school_id,
                        year_id=year.id,
                        name={"en": label},
                        kind="term",
                        position=i,
                        start_date=ts,
                        end_date=te,
                    )
                )
        await db.flush()
    await audit(
        db,
        "academic.year.created",
        target_type="academic_year",
        target_id=year.id,
        changes={
            "name": year.name,
            "start": str(start),
            "end": str(end),
            "board": board,
            "early_start_reason": early_start_reason,
        },
    )
    return year


async def get_year(db: AsyncSession, year_id: uuid.UUID) -> AcademicYear:
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="academic.year_not_found")
    return year


def require_open(year: AcademicYear) -> None:
    if year.status == "closed":
        raise Conflict("This year is closed", code="academic.year_closed")


async def terms(db: AsyncSession, year_id: uuid.UUID) -> list[AcademicTerm]:
    rows = await db.execute(
        select(AcademicTerm)
        .where(AcademicTerm.year_id == year_id)
        .order_by(AcademicTerm.start_date)
    )
    return list(rows.scalars())


async def change_year(
    db: AsyncSession, year: AcademicYear, name: str | None, start: date | None, end: date | None
) -> dict[str, object]:
    require_open(year)
    new_start, new_end = start or year.start_date, end or year.end_date
    _check_dates(new_start, new_end)
    outside = [
        t for t in await terms(db, year.id) if t.start_date < new_start or t.end_date > new_end
    ]
    if outside:
        raise ValidationFailed(
            "Some terms would fall outside the year; change them first",
            code="academic.terms_outside",
        )
    diff: dict[str, object] = {}
    for field, value in (("name", name), ("start_date", start), ("end_date", end)):
        if value is not None and getattr(year, field) != value:
            diff[field] = {"before": str(getattr(year, field)), "after": str(value)}
            setattr(year, field, value)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "This year overlaps another year of the school, or its name is taken",
            code="academic.year_overlap",
        ) from exc
    if diff:
        await audit(
            db,
            "academic.year.changed",
            target_type="academic_year",
            target_id=year.id,
            changes=diff,
        )
    return diff


async def activate(db: AsyncSession, year: AcademicYear) -> AcademicYear | None:
    """Make a planning year active; the school's current active year closes. Returns the
    year that was closed."""
    if year.status != "planning":
        raise Conflict("Only a year in planning can be activated", code="academic.year_status")
    if not await terms(db, year.id):
        raise ValidationFailed("Add at least one term first", code="academic.year_no_terms")
    previous = (
        await db.execute(
            select(AcademicYear)
            .where(AcademicYear.school_id == year.school_id, AcademicYear.status == "active")
            .with_for_update()
        )
    ).scalar_one_or_none()
    if previous is not None:
        if previous.start_date > year.start_date:
            raise Conflict("A later year is already active", code="academic.year_order")
        await db.execute(
            update(AcademicYear).where(AcademicYear.id == previous.id).values(status="closed")
        )
    year.status = "active"
    await db.flush()
    await emit(
        db,
        "academic.year.activated",
        {"year_id": str(year.id), "closed_year_id": str(previous.id) if previous else None},
    )
    await audit(
        db,
        "academic.year.activated",
        target_type="academic_year",
        target_id=year.id,
        changes={"closed_year": str(previous.id) if previous else None},
    )
    if previous is not None:
        await db.refresh(previous)
    return previous


async def add_term(
    db: AsyncSession, year: AcademicYear, name: dict[str, str], kind: str, start: date, end: date
) -> AcademicTerm:
    require_open(year)
    if start < year.start_date or end > year.end_date or end < start:
        raise ValidationFailed("A term must sit inside its year", code="academic.term_dates")
    existing = await terms(db, year.id)
    term = AcademicTerm(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        name=name,
        kind=kind,
        position=len(existing) + 1,
        start_date=start,
        end_date=end,
    )
    db.add(term)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("Terms can't overlap", code="academic.term_overlap") from exc
    await _renumber(db, year.id)
    await audit(
        db,
        "academic.term.created",
        target_type="academic_term",
        target_id=term.id,
        changes={"name": name, "start": str(start), "end": str(end)},
    )
    return term


async def _renumber(db: AsyncSession, year_id: uuid.UUID) -> None:
    for i, t in enumerate(await terms(db, year_id), start=1):
        t.position = i
    await db.flush()


async def change_term(
    db: AsyncSession, year: AcademicYear, term: AcademicTerm, changes: dict[str, object]
) -> AcademicTerm:
    require_open(year)
    start = changes.get("start_date", term.start_date)
    end = changes.get("end_date", term.end_date)
    assert isinstance(start, date)
    assert isinstance(end, date)
    if start < year.start_date or end > year.end_date or end < start:
        raise ValidationFailed("A term must sit inside its year", code="academic.term_dates")
    for k, v in changes.items():
        setattr(term, k, v)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("Terms can't overlap", code="academic.term_overlap") from exc
    await _renumber(db, year.id)
    await audit(
        db,
        "academic.term.changed",
        target_type="academic_term",
        target_id=term.id,
        changes={k: str(v) for k, v in changes.items()},
    )
    return term


async def delete_term(db: AsyncSession, year: AcademicYear, term: AcademicTerm) -> None:
    require_open(year)
    if year.status == "active":
        raise Conflict(
            "Terms of the active year can be changed but not removed", code="academic.term_in_use"
        )
    await db.delete(term)
    await db.flush()
    await _renumber(db, year.id)
    await audit(db, "academic.term.deleted", target_type="academic_term", target_id=term.id)
