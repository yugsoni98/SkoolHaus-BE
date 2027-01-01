"""Who teaches what. Current assignments in the active year also decide what a teacher with
the section scope can see."""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import NotFound, ValidationFailed
from app.modules.academic.models import (
    AcademicYear,
    ClassSubject,
    Section,
    TeachingAssignment,
)
from app.modules.academic.years import require_open
from app.modules.access import permissions
from app.modules.audit.writer import audit
from app.modules.identity.models import UserAccount

KINDS = ("class_teacher", "subject_teacher", "co_teacher")


def _today() -> date:
    return school_today()


def _current(today: date) -> Any:
    return (TeachingAssignment.valid_from <= today) & or_(
        TeachingAssignment.valid_until.is_(None), TeachingAssignment.valid_until >= today
    )


async def taught_sections(
    db: AsyncSession, account_id: uuid.UUID
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(section, school) pairs the account teaches today in an active year."""
    rows = await db.execute(
        select(TeachingAssignment.section_id, TeachingAssignment.school_id)
        .join(AcademicYear, AcademicYear.id == TeachingAssignment.year_id)
        .where(
            TeachingAssignment.account_id == account_id,
            AcademicYear.status == "active",
            _current(_today()),
        )
        .distinct()
    )
    return [(s, sc) for s, sc in rows.all()]


permissions.set_section_resolver(taught_sections)


async def _subject_in_plan(db: AsyncSession, section: Section, subject_id: uuid.UUID) -> bool:
    lines = (
        (
            await db.execute(
                select(ClassSubject.section_ids).where(
                    ClassSubject.class_id == section.class_id, ClassSubject.subject_id == subject_id
                )
            )
        )
        .scalars()
        .all()
    )
    return any(not ids or str(section.id) in ids for ids in lines)


async def assign(
    db: AsyncSession,
    year: AcademicYear,
    section: Section,
    account_id: uuid.UUID,
    subject_id: uuid.UUID | None,
    kind: str,
    valid_from: date | None,
    actor_id: uuid.UUID | None,
) -> TeachingAssignment:
    require_open(year)
    account = await db.get(UserAccount, account_id)
    if account is None or account.kind != "staff" or account.status not in ("active", "invited"):
        raise ValidationFailed(
            "Teachers must be active or invited staff accounts", code="academic.teacher_invalid"
        )
    if kind == "class_teacher":
        if subject_id is not None:
            raise ValidationFailed(
                "A class teacher assignment takes no subject", code="academic.assignment_shape"
            )
    else:
        if subject_id is None:
            raise ValidationFailed("Say which subject they teach", code="academic.assignment_shape")
        if not await _subject_in_plan(db, section, subject_id):
            raise ValidationFailed(
                "That subject isn't in this section's plan", code="academic.subject_not_in_plan"
            )
    start = valid_from or max(_today(), year.start_date)
    if not year.start_date <= start <= year.end_date:
        raise ValidationFailed(
            "The start date must fall inside the year", code="academic.assignment_dates"
        )
    ended: list[uuid.UUID] = []
    if kind in ("class_teacher", "subject_teacher"):
        # One class teacher per section, and one subject teacher per subject in a section:
        # the newcomer ends the current one on the day before, so history stays.
        stmt = select(TeachingAssignment).where(
            TeachingAssignment.section_id == section.id,
            TeachingAssignment.kind == kind,
            or_(TeachingAssignment.valid_until.is_(None), TeachingAssignment.valid_until >= start),
        )
        if kind == "subject_teacher":
            stmt = stmt.where(TeachingAssignment.subject_id == subject_id)
        for prev in (await db.execute(stmt.with_for_update())).scalars():
            if prev.account_id == account_id and prev.valid_from <= start:
                raise ValidationFailed(
                    "They already hold this assignment", code="academic.assignment_exists"
                )
            if prev.valid_from >= start:
                await db.delete(prev)  # it never started; the new one takes its place
            else:
                prev.valid_until = start - timedelta(days=1)
            ended.append(prev.account_id)
    row = TeachingAssignment(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        account_id=account_id,
        section_id=section.id,
        subject_id=subject_id,
        kind=kind,
        valid_from=start,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await permissions.invalidate(db, year.org_id, [account_id, *ended])
    await emit(db, "academic.teaching_assignment.changed", {"section_id": str(section.id)})
    await audit(
        db,
        "academic.teaching_assignment.created",
        target_type="section",
        target_id=section.id,
        changes={
            "account_id": str(account_id),
            "kind": kind,
            "subject_id": str(subject_id) if subject_id else None,
            "valid_from": str(start),
            "replaced": [str(a) for a in ended],
        },
    )
    return row


async def end(
    db: AsyncSession, year: AcademicYear, row: TeachingAssignment, valid_until: date
) -> TeachingAssignment:
    require_open(year)
    if valid_until < row.valid_from or valid_until > year.end_date:
        raise ValidationFailed(
            "The end date must fall between the start and the year's end",
            code="academic.assignment_dates",
        )
    row.valid_until = valid_until
    await db.flush()
    await permissions.invalidate(db, year.org_id, [row.account_id])
    await emit(db, "academic.teaching_assignment.changed", {"section_id": str(row.section_id)})
    await audit(
        db,
        "academic.teaching_assignment.ended",
        target_type="section",
        target_id=row.section_id,
        changes={"account_id": str(row.account_id), "valid_until": str(valid_until)},
    )
    return row


async def get(db: AsyncSession, assignment_id: uuid.UUID) -> TeachingAssignment:
    row = await db.get(TeachingAssignment, assignment_id)
    if row is None:
        raise NotFound(code="academic.assignment_not_found")
    return row


def out(row: TeachingAssignment) -> dict[str, Any]:
    today = _today()
    return {
        "id": str(row.id),
        "year_id": str(row.year_id),
        "account_id": str(row.account_id),
        "section_id": str(row.section_id),
        "subject_id": str(row.subject_id) if row.subject_id else None,
        "kind": row.kind,
        "valid_from": row.valid_from.isoformat(),
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "current": row.valid_from <= today
        and (row.valid_until is None or row.valid_until >= today),
    }
