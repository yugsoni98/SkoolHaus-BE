"""The staff dashboard for one school, in one answer.

Each part is there only when the school has its module on and the person may read it for
that school, so a figure on the dashboard is always a real one, never a sample. A part
that is missing means "not for you here"; a part with zeros means "nothing yet"."""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.academic.models import AcademicYear, CalendarEntry, SchoolClass, Section
from app.modules.access.actor import Actor
from app.modules.home import build

EVENT_DAYS = 30
EVENTS_SHOWN = 6


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _last_month(d: date) -> tuple[date, date]:
    end = _month_start(d) - timedelta(days=1)
    return end.replace(day=1), end


async def _count(db: AsyncSession, stmt: Any) -> int:
    return int((await db.execute(stmt)).scalar_one() or 0)


async def summary(
    db: AsyncSession, registry: Any, actor: Actor, school_id: uuid.UUID, today: date
) -> dict[str, Any]:
    enabled = (await build.modules_on(db, {school_id})).get(school_id, set())

    def on(key: str) -> bool:
        m = registry.by_key.get(key)
        return m is not None and (m.kind == "core" or key in enabled)

    def whole(code: str) -> bool:
        return actor.can(code, school_id)

    year = (
        await db.execute(
            select(AcademicYear).where(
                AcademicYear.school_id == school_id, AcademicYear.status == "active"
            )
        )
    ).scalar_one_or_none()

    out: dict[str, Any] = {
        "school_id": str(school_id),
        "date": today.isoformat(),
        "modules": sorted(k for k in registry.by_key if on(k)),
        "year": {"id": str(year.id), "name": year.name} if year else None,
    }

    if whole("people.student.read"):
        from app.modules.people.models import Student

        base = (
            select(func.count())
            .select_from(Student)
            .where(Student.school_id == school_id, Student.status == "enrolled")
        )
        out["students"] = {
            "scope": "school",
            "enrolled": await _count(db, base),
            "joined_this_month": await _count(
                db, base.where(Student.admission_date >= _month_start(today))
            ),
        }
    elif actor.has("people.student.read") and year is not None:
        from app.modules.people.models import Enrolment

        sections = actor.scope_for("people.student.read").sections
        out["students"] = {
            "scope": "my_sections",
            "enrolled": await _count(
                db,
                select(func.count())
                .select_from(Enrolment)
                .where(
                    Enrolment.year_id == year.id,
                    Enrolment.section_id.in_(list(sections)),
                    Enrolment.status == "active",
                ),
            )
            if sections
            else 0,
            "sections": len(sections),
        }

    if whole("people.staff.read"):
        from app.modules.people.models import StaffProfile

        base = (
            select(func.count())
            .select_from(StaffProfile)
            .where(StaffProfile.main_school_id == school_id, StaffProfile.status == "active")
        )
        out["staff"] = {
            "active": await _count(db, base),
            "joined_this_month": await _count(
                db, base.where(StaffProfile.joined_on >= _month_start(today))
            ),
        }

    if actor.has("academic.structure.read") and actor.scope_for(
        "academic.structure.read"
    ).touches_school(school_id):
        classes = sections_n = 0
        if year is not None:
            classes = await _count(
                db,
                select(func.count())
                .select_from(SchoolClass)
                .where(SchoolClass.year_id == year.id, SchoolClass.status == "open"),
            )
            sections_n = await _count(
                db,
                select(func.count())
                .select_from(Section)
                .where(Section.year_id == year.id, Section.status == "open"),
            )
        out["classes"] = {"classes": classes, "sections": sections_n}

    if on("fees") and whole("fees.report.read"):
        from app.modules.fees.models import Payment

        async def collected(start: date, end: date) -> int:
            return await _count(
                db,
                select(func.coalesce(func.sum(Payment.amount - Payment.refunded), 0)).where(
                    Payment.school_id == school_id,
                    Payment.received_on >= start,
                    Payment.received_on <= end,
                    Payment.status.in_(("cleared", "refunded")),
                ),
            )

        last_start, last_end = _last_month(today)
        out["fees"] = {
            "collected_this_month": await collected(_month_start(today), today),
            "collected_last_month": await collected(last_start, last_end),
        }

    out["pending"] = await _pending(db, actor, school_id, on, whole, year)

    if year is not None and (
        actor.has("academic.calendar.read")
        and actor.scope_for("academic.calendar.read").touches_school(school_id)
    ):
        rows = await db.execute(
            select(CalendarEntry)
            .where(
                CalendarEntry.year_id == year.id,
                CalendarEntry.start_date <= today + timedelta(days=EVENT_DAYS),
                CalendarEntry.end_date >= today,
            )
            .order_by(CalendarEntry.start_date)
            .limit(EVENTS_SHOWN)
        )
        out["events"] = [build.entry_out(e) for e in rows.scalars()]

    return out


async def _pending(
    db: AsyncSession,
    actor: Actor,
    school_id: uuid.UUID,
    on: Any,
    whole: Any,
    year: AcademicYear | None,
) -> list[dict[str, Any]]:
    """Things waiting on this person: each one only where they are the one who acts on it."""
    items: list[dict[str, Any]] = []

    if on("attendance") and actor.has("attendance.leave.approve"):
        from app.modules.attendance.models import LeaveRequest
        from app.modules.people.models import Enrolment

        scope = actor.scope_for("attendance.leave.approve")
        stmt = (
            select(func.count())
            .select_from(LeaveRequest)
            .where(
                LeaveRequest.school_id == school_id,
                LeaveRequest.status == "pending",
                LeaveRequest.student_id.is_not(None),
            )
        )
        if not scope.covers_school(school_id):
            # A class teacher acts on leave for the pupils of their own sections.
            stmt = stmt.where(
                LeaveRequest.student_id.in_(
                    select(Enrolment.student_id).where(
                        Enrolment.section_id.in_(list(scope.sections)),
                        Enrolment.status == "active",
                    )
                )
            )
        if scope.covers_school(school_id) or scope.sections:
            items.append({"key": "leave", "count": await _count(db, stmt), "module": "attendance"})

    if whole("admissions.decide"):
        from app.modules.admissions.models import Application

        items.append(
            {
                "key": "applications",
                "count": await _count(
                    db,
                    select(func.count())
                    .select_from(Application)
                    .where(
                        Application.school_id == school_id,
                        Application.status.in_(("submitted", "verified")),
                    ),
                ),
                "module": "admissions",
            }
        )

    if on("exams") and whole("exams.marks.approve"):
        from app.modules.exams.models import MarkSheet

        items.append(
            {
                "key": "mark_sheets",
                "count": await _count(
                    db,
                    select(func.count())
                    .select_from(MarkSheet)
                    .where(
                        MarkSheet.school_id == school_id,
                        MarkSheet.status == "submitted",
                        MarkSheet.submitted_by != actor.account_id,
                    ),
                ),
                "module": "exams",
            }
        )

    if on("fees") and whole("fees.concession.approve"):
        from app.modules.fees.models import StudentConcession

        items.append(
            {
                "key": "concessions",
                "count": await _count(
                    db,
                    select(func.count())
                    .select_from(StudentConcession)
                    .where(
                        StudentConcession.school_id == school_id,
                        StudentConcession.status == "pending",
                    ),
                ),
                "module": "fees",
            }
        )

    if on("fees") and whole("fees.structure.approve") and year is not None:
        from app.modules.fees.models import FeeStructure

        items.append(
            {
                "key": "fee_structures",
                "count": await _count(
                    db,
                    select(func.count())
                    .select_from(FeeStructure)
                    .where(FeeStructure.year_id == year.id, FeeStructure.status == "draft"),
                ),
                "module": "fees",
            }
        )

    if whole("people.privacy.manage"):
        from app.modules.people.models import DataRequest

        items.append(
            {
                "key": "data_requests",
                "count": await _count(
                    db,
                    select(func.count())
                    .select_from(DataRequest)
                    .where(DataRequest.school_id == school_id, DataRequest.status == "open"),
                ),
                "module": "people",
            }
        )

    return items
