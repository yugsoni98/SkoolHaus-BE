"""Admission cycles, seat plans, enquiries and applications.

RTE section 13 bars screening children or parents at admission, so the assessment step exists
only from the grade a school's setting names (class 9 by default). Rejections always carry a
reason, and an application with a defect gets a fix-it window before it can be rejected, as the
Supreme Court asked in January 2026."""

import math
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.files.sequences import next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import AcademicYear
from app.modules.admissions.models import (
    AdmissionCycle,
    Application,
    ApplicationEvent,
    Enquiry,
    SeatPlan,
)
from app.modules.admissions.schemas import ApplicationIn, CycleIn, SeatIn
from app.modules.audit.writer import audit
from app.modules.identity.normalise import normalise_phone
from app.modules.people import gov_ids
from app.modules.people.settings import AdmissionsSettings
from app.modules.platform.lists import GRADE_CODES, GRADE_ORDER
from app.modules.platform.models import School

ACTIVE = ("submitted", "needs_fixing", "verified", "waitlisted", "offered", "accepted")
HOLDS_SEAT = ("offered", "accepted", "enrolled")
MOVES: dict[str, tuple[str, ...]] = {
    "submitted": ("needs_fixing", "verified", "rejected", "withdrawn"),
    "needs_fixing": ("submitted", "rejected", "withdrawn"),
    "verified": ("offered", "waitlisted", "rejected", "withdrawn"),
    "waitlisted": ("offered", "rejected", "withdrawn"),
    "offered": ("accepted", "withdrawn", "rejected"),
    "accepted": ("withdrawn",),
}


async def get_cycle(db: AsyncSession, cycle_id: uuid.UUID) -> AdmissionCycle:
    row = await db.get(AdmissionCycle, cycle_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def create_cycle(
    db: AsyncSession, body: CycleIn, actor_id: uuid.UUID | None
) -> AdmissionCycle:
    year = await db.get(AcademicYear, body.year_id)
    if year is None:
        raise NotFound(code="academic.year_not_found")
    if year.status == "closed":
        raise Conflict(
            "Admissions can't be opened for a closed year", code="admissions.year_closed"
        )
    if body.closes_on < body.opens_on:
        raise ValidationFailed("The cycle must close after it opens", code="admissions.cycle_dates")
    row = AdmissionCycle(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        name=body.name,
        opens_on=body.opens_on,
        closes_on=body.closes_on,
        required_documents=body.required_documents,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "admissions.cycle.created",
        target_type="admission_cycle",
        target_id=row.id,
        changes={"year_id": str(year.id)},
    )
    return row


async def change_cycle(
    db: AsyncSession, row: AdmissionCycle, data: dict[str, Any]
) -> AdmissionCycle:
    for k, v in data.items():
        if v is not None:
            setattr(row, k, v)
    if row.closes_on < row.opens_on:
        raise ValidationFailed("The cycle must close after it opens", code="admissions.cycle_dates")
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "Another cycle for this year is already open", code="admissions.cycle_open"
        ) from exc
    await audit(
        db,
        "admissions.cycle.updated",
        target_type="admission_cycle",
        target_id=row.id,
        changes={"fields": sorted(data)},
    )
    return row


def rte_seats_for(total: int, grade: str, s: AdmissionsSettings) -> int:
    if grade not in s.rte_entry_grades:
        return 0
    raw = total * s.rte_percent / 100
    if s.rte_rounding == "up":
        return math.ceil(raw)
    if s.rte_rounding == "down":
        return math.floor(raw)
    return math.floor(raw + 0.5)


async def set_seats(
    db: AsyncSession,
    cycle: AdmissionCycle,
    seats: list[SeatIn],
    s: AdmissionsSettings,
    actor_id: uuid.UUID | None,
) -> list[SeatPlan]:
    existing = {
        p.grade_level: p
        for p in (await db.execute(select(SeatPlan).where(SeatPlan.cycle_id == cycle.id))).scalars()
    }
    out = []
    for item in seats:
        if item.grade_level not in GRADE_CODES:
            raise ValidationFailed(f"Unknown grade {item.grade_level}", code="academic.grade")
        worked = rte_seats_for(item.total_seats, item.grade_level, s)
        rte = worked if item.rte_seats is None else item.rte_seats
        if rte != worked and not item.rte_reason:
            raise ValidationFailed(
                f"The RTE share for {item.grade_level} works out to {worked} seats. Give a "
                "reason to set another number.",
                code="admissions.rte_reason",
                details={"grade_level": item.grade_level, "worked_out": worked},
            )
        if rte > item.total_seats:
            raise ValidationFailed("RTE seats can't exceed the total", code="admissions.rte_seats")
        row = existing.get(item.grade_level) or SeatPlan(
            id=uuid7(),
            org_id=cycle.org_id,
            school_id=cycle.school_id,
            cycle_id=cycle.id,
            grade_level=item.grade_level,
            created_by=actor_id,
        )
        row.total_seats, row.rte_seats, row.quotas = item.total_seats, rte, item.quotas
        row.rte_reason = item.rte_reason if rte != worked else None
        db.add(row)
        out.append(row)
    await db.flush()
    await audit(
        db,
        "admissions.seats.set",
        target_type="admission_cycle",
        target_id=cycle.id,
        changes={
            p.grade_level: {"total": p.total_seats, "rte": p.rte_seats, "reason": p.rte_reason}
            for p in out
        },
    )
    return out


async def seats(db: AsyncSession, cycle_id: uuid.UUID) -> list[dict[str, Any]]:
    plans = (
        (
            await db.execute(
                select(SeatPlan).where(SeatPlan.cycle_id == cycle_id).order_by(SeatPlan.grade_level)
            )
        )
        .scalars()
        .all()
    )
    taken = dict(
        ((g, p), n)
        for g, p, n in (
            await db.execute(
                select(Application.grade_level, Application.pool, func.count())
                .where(Application.cycle_id == cycle_id, Application.status.in_(HOLDS_SEAT))
                .group_by(Application.grade_level, Application.pool)
            )
        ).all()
    )
    out = []
    for p in sorted(plans, key=lambda x: GRADE_ORDER.get(x.grade_level, 0)):
        general = p.total_seats - p.rte_seats
        out.append(
            {
                "grade_level": p.grade_level,
                "total_seats": p.total_seats,
                "rte_seats": p.rte_seats,
                "general_seats": general,
                "rte_reason": p.rte_reason,
                "quotas": p.quotas,
                "rte_filled": taken.get((p.grade_level, "rte"), 0),
                "general_filled": taken.get((p.grade_level, "general"), 0),
            }
        )
    return out


def min_age(grade: str, s: AdmissionsSettings) -> int:
    """Class 1 at the setting (6 by default), a year less for each preschool year before it."""
    return s.class_1_min_age + GRADE_ORDER[grade] - GRADE_ORDER["1"]


def age_on(birth: date, on: date) -> tuple[int, int]:
    months = (on.year - birth.year) * 12 + on.month - birth.month - (on.day < birth.day)
    return months // 12, months % 12


def cutoff(year: AcademicYear, s: AdmissionsSettings) -> date:
    y = year.start_date.year
    try:
        return date(y, s.age_cutoff_month, s.age_cutoff_day)
    except ValueError:
        return date(y, s.age_cutoff_month, 28)


async def _log(
    db: AsyncSession,
    app: Application,
    before: str | None,
    after: str,
    note: str | None,
    by: uuid.UUID | None,
) -> None:
    db.add(
        ApplicationEvent(
            id=uuid7(),
            org_id=app.org_id,
            school_id=app.school_id,
            application_id=app.id,
            from_status=before,
            to_status=after,
            note=note,
            by=by,
        )
    )
    await db.flush()


async def create_application(
    db: AsyncSession,
    cycle: AdmissionCycle,
    body: ApplicationIn,
    s: AdmissionsSettings,
    source: str,
    actor_id: uuid.UUID | None,
) -> Application:
    if cycle.status != "open":
        raise Conflict("This admission cycle isn't open", code="admissions.cycle_not_open")
    if body.grade_level not in GRADE_CODES:
        raise ValidationFailed("Unknown grade", code="academic.grade")
    plan = (
        await db.execute(
            select(SeatPlan).where(
                SeatPlan.cycle_id == cycle.id, SeatPlan.grade_level == body.grade_level
            )
        )
    ).scalar_one_or_none()
    if plan is None:
        raise ValidationFailed(
            "This school isn't admitting to that class in this cycle",
            code="admissions.grade_not_offered",
        )
    if body.pool == "rte" and plan.rte_seats == 0:
        raise ValidationFailed(
            "There are no RTE seats in that class", code="admissions.no_rte_seats"
        )
    year = await db.get(AcademicYear, cycle.year_id)
    school = await db.get(School, cycle.school_id)
    assert year is not None
    assert school is not None
    years, months = age_on(body.child.birth_date, cutoff(year, s))
    age_ok = years >= min_age(body.grade_level, s)
    phones = [g.phone for g in body.guardians if g.phone]
    if not phones:
        raise ValidationFailed(
            "Give at least one guardian's phone number", code="admissions.phone_needed"
        )
    seq = await next_number(db, cycle.org_id, cycle.school_id, "application", year.start_date.year)
    row = Application(
        id=uuid7(),
        org_id=cycle.org_id,
        school_id=cycle.school_id,
        cycle_id=cycle.id,
        application_number=f"{school.code}/APP/{year.start_date.year}/{seq:04d}",
        grade_level=body.grade_level,
        pool=body.pool,
        child=gov_ids.seal_json(body.child.model_dump(mode="json")),  # PEN, APAAR sealed
        guardians=[g.model_dump(mode="json") for g in body.guardians],
        phone=normalise_phone(phones[0]),
        age_years=years,
        age_months=months,
        age_ok=age_ok,
        age_override_reason=body.age_override_reason,
        priority=body.priority,
        source=source,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await _log(db, row, None, "submitted", None, actor_id)
    if body.enquiry_id:
        enquiry = await db.get(Enquiry, body.enquiry_id)
        if enquiry is not None and enquiry.cycle_id == cycle.id:
            enquiry.status, enquiry.application_id = "converted", row.id
    await audit(
        db,
        "admissions.application.created",
        target_type="application",
        target_id=row.id,
        changes={
            "grade_level": body.grade_level,
            "pool": body.pool,
            "source": source,
            "age_ok": age_ok,
        },
    )
    await emit(db, "admissions.application.submitted", {"application_id": str(row.id)})
    return row


async def _seat_free(db: AsyncSession, app: Application) -> bool:
    """Whether a seat is free for this application. The class's seat plan stays locked until
    the transaction ends, so two offers made at the same moment can't share the last seat."""
    plan = (
        await db.execute(
            select(SeatPlan)
            .where(SeatPlan.cycle_id == app.cycle_id, SeatPlan.grade_level == app.grade_level)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    cap = plan.rte_seats if app.pool == "rte" else plan.total_seats - plan.rte_seats
    taken = (
        await db.execute(
            select(func.count())
            .select_from(Application)
            .where(
                Application.cycle_id == app.cycle_id,
                Application.grade_level == app.grade_level,
                Application.pool == app.pool,
                Application.status.in_(HOLDS_SEAT),
                Application.id != app.id,
            )
        )
    ).scalar_one()
    return bool(taken < cap)


async def move(
    db: AsyncSession,
    app: Application,
    to: str,
    note: str | None,
    s: AdmissionsSettings,
    actor_id: uuid.UUID | None,
) -> Application:
    before = app.status
    if to not in MOVES.get(before, ()):
        raise Conflict(
            f"An application that is {before.replace('_', ' ')} can't move to "
            f"{to.replace('_', ' ')}",
            code="admissions.bad_move",
        )
    today = school_today()
    if to == "needs_fixing":
        if not note:
            raise ValidationFailed("Say what needs fixing", code="admissions.defect_note")
        app.defect_note, app.defect_due = note, today + timedelta(days=s.defect_days)
    if to == "rejected":
        if not note:
            raise ValidationFailed(
                "Every rejection needs a written reason", code="admissions.reject_reason"
            )
        if before == "needs_fixing" and app.defect_due and today <= app.defect_due:
            raise Conflict(
                f"The family can fix this until {app.defect_due.isoformat()}",
                code="admissions.fix_window_open",
            )
        app.reject_reason = note
    if to == "submitted":
        app.defect_note = app.defect_due = None
    if to == "verified" and not app.age_ok and not app.age_override_reason:
        raise ValidationFailed(
            f"The child is {app.age_years} years {app.age_months} months on the cut-off date, "
            "below the minimum for this class. Record a reason to go ahead.",
            code="admissions.age_below_minimum",
        )
    if to == "offered":
        if not await _seat_free(db, app):
            raise Conflict(
                "No seat is free in this class and pool; use the waiting list",
                code="admissions.no_seat",
            )
        app.offered_at = datetime.now(UTC)
    app.status = to
    app.updated_by = actor_id
    await db.flush()
    await _log(db, app, before, to, note, actor_id)
    await audit(
        db,
        f"admissions.application.{to}",
        target_type="application",
        target_id=app.id,
        changes={"from": before, "note": note},
    )
    await emit(db, "admissions.application.status", {"application_id": str(app.id), "status": to})
    return app


def screening_allowed(grade: str, s: AdmissionsSettings) -> bool:
    return GRADE_ORDER.get(grade, 0) >= GRADE_ORDER.get(s.screening_from_grade, 99)


async def get_application(db: AsyncSession, application_id: uuid.UUID) -> Application:
    row = await db.get(Application, application_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def history(db: AsyncSession, app_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(ApplicationEvent)
            .where(ApplicationEvent.application_id == app_id)
            .order_by(ApplicationEvent.created_at, ApplicationEvent.id)
        )
    ).scalars()
    return [
        {
            "from": e.from_status,
            "to": e.to_status,
            "note": e.note,
            "at": e.created_at.isoformat() if e.created_at else None,
        }
        for e in rows
    ]


def application_out(a: Application) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "cycle_id": str(a.cycle_id),
        "application_number": a.application_number,
        "grade_level": a.grade_level,
        "pool": a.pool,
        "child": gov_ids.open_json(a.child, full=False),
        "guardians": a.guardians,
        "status": a.status,
        "defect_note": a.defect_note,
        "defect_due": a.defect_due.isoformat() if a.defect_due else None,
        "reject_reason": a.reject_reason,
        "age": {"years": a.age_years, "months": a.age_months, "ok": a.age_ok},
        "age_override_reason": a.age_override_reason,
        "priority": a.priority,
        "assessment": a.assessment,
        "source": a.source,
        "student_id": str(a.student_id) if a.student_id else None,
    }


def enquiry_out(e: Enquiry) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "cycle_id": str(e.cycle_id),
        "child_name": e.child_name,
        "birth_date": e.birth_date.isoformat() if e.birth_date else None,
        "grade_level": e.grade_level,
        "guardian_name": e.guardian_name,
        "phone": e.phone,
        "email": e.email,
        "source": e.source,
        "status": e.status,
        "follow_up_on": e.follow_up_on.isoformat() if e.follow_up_on else None,
        "assigned_to": str(e.assigned_to) if e.assigned_to else None,
        "note": e.note,
        "application_id": str(e.application_id) if e.application_id else None,
    }


def cycle_out(c: AdmissionCycle) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "school_id": str(c.school_id),
        "year_id": str(c.year_id),
        "name": c.name,
        "opens_on": c.opens_on.isoformat(),
        "closes_on": c.closes_on.isoformat(),
        "status": c.status,
        "required_documents": c.required_documents,
    }
