"""The register for one section, one day and one period (0 for daily attendance).

A teacher sends the whole class in one call. Pupils left out count as present, or as on
leave where leave was approved. Each save carries the version it was read at, so two
teachers never overwrite each other quietly."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.modules.academic import calendar
from app.modules.academic.models import AcademicYear, Section
from app.modules.attendance.models import (
    MARKS,
    AbsenceEvent,
    AttendanceMark,
    AttendanceSession,
    LeaveRequest,
)
from app.modules.attendance.settings import AttendanceSettings
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.people.models import Enrolment, Student
from app.modules.people.students import full_name

IST = ZoneInfo("Asia/Kolkata")


def today() -> date:
    """Schools keep Indian time."""
    return school_today()


@dataclass(frozen=True)
class MarkIn:
    student_id: uuid.UUID
    mark: str
    note: str | None = None


def section_on(e: Enrolment, on: date) -> uuid.UUID:
    """The section a pupil was in on a day. A move writes its date into the enrolment's
    section history, so past registers keep the pupil where they were then."""
    moves = [h for h in (e.section_history or []) if "to" in h and "on" in h]
    if not moves:
        return e.section_id
    here = str(moves[0]["from"])
    for h in moves:
        if date.fromisoformat(str(h["on"])) <= on:
            here = str(h["to"])
    return uuid.UUID(here)


async def roster(
    db: AsyncSession, section: Section, on: date
) -> list[tuple[Student, Person, Enrolment]]:
    """The section's pupils on a day: those enrolled then, in this section then."""
    sid = str(section.id)
    rows = (
        await db.execute(
            select(Student, Person, Enrolment)
            .join(Enrolment, Enrolment.student_id == Student.id)
            .join(Person, Person.id == Student.person_id)
            .where(
                or_(
                    Enrolment.section_id == section.id,
                    Enrolment.section_history.contains([{"from": sid}]),
                    Enrolment.section_history.contains([{"to": sid}]),
                ),
                Enrolment.joined_on <= on,
                or_(Enrolment.left_on.is_(None), Enrolment.left_on >= on),
            )
            .order_by(Enrolment.roll_number.nulls_last(), Person.first_name, Person.last_name)
        )
    ).all()
    return [(s, p, e) for s, p, e in rows if section_on(e, on) == section.id]


async def leave_on(db: AsyncSession, ids: list[uuid.UUID], on: date) -> set[uuid.UUID]:
    if not ids:
        return set()
    found = await db.execute(
        select(LeaveRequest.student_id).where(
            LeaveRequest.student_id.in_(ids),
            LeaveRequest.status == "approved",
            LeaveRequest.from_date <= on,
            LeaveRequest.to_date >= on,
        )
    )
    return {x for x in found.scalars() if x is not None}


def _check_period(settings: AttendanceSettings, period: int) -> None:
    if settings.mode == "daily" and period != 0:
        raise ValidationFailed("This school takes attendance once a day", code="attendance.daily")
    if settings.mode == "period" and not 1 <= period <= settings.periods_per_day:
        raise ValidationFailed(
            f"Give a period from 1 to {settings.periods_per_day}", code="attendance.period"
        )


def window_closed(on: date, settings: AttendanceSettings, now: datetime) -> bool:
    """The window runs from the end of the day the register is for."""
    end_of_day = datetime.combine(on + timedelta(days=1), time(0), IST)
    return now > end_of_day + timedelta(hours=settings.edit_window_hours)


async def _session(
    db: AsyncSession, section_id: uuid.UUID, on: date, period: int, lock: bool = False
) -> AttendanceSession | None:
    stmt = select(AttendanceSession).where(
        AttendanceSession.section_id == section_id,
        AttendanceSession.on_date == on,
        AttendanceSession.period == period,
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def read(
    db: AsyncSession,
    section: Section,
    year: AcademicYear,
    on: date,
    period: int,
    settings: AttendanceSettings,
    can_edit_late: bool,
) -> dict[str, Any]:
    _check_period(settings, period)
    target = calendar.Target(class_id=section.class_id, section_id=section.id)
    working = year.start_date <= on <= year.end_date and await calendar.is_working_day(
        db, year, on, target
    )
    people = await roster(db, section, on)
    session = await _session(db, section.id, on, period)
    marks: dict[uuid.UUID, AttendanceMark] = {}
    if session is not None:
        marks = {
            m.student_id: m
            for m in (
                await db.execute(
                    select(AttendanceMark).where(AttendanceMark.session_id == session.id)
                )
            ).scalars()
        }
    on_leave = await leave_on(db, [s.id for s, _, _ in people], on)
    now = datetime.now(UTC)
    return {
        "section_id": str(section.id),
        "date": on.isoformat(),
        "period": period,
        "working_day": working,
        "taken": session is not None,
        "version": session.version if session else 0,
        "voided": session is not None and session.voided_at is not None,
        "void_reason": session.void_reason if session else None,
        "editable": working
        and (session is None or session.voided_at is None)
        and on <= datetime.now(IST).date()
        and (can_edit_late or not window_closed(on, settings, now)),
        "students": [
            {
                "student_id": str(s.id),
                "name": full_name(p),
                "roll_number": e.roll_number,
                "mark": marks[s.id].mark if s.id in marks else None,
                "note": marks[s.id].note if s.id in marks else None,
                "on_leave": s.id in on_leave,
            }
            for s, p, e in people
        ],
    }


async def save(
    db: AsyncSession,
    section: Section,
    year: AcademicYear,
    on: date,
    period: int,
    marks: list[MarkIn],
    version: int,
    subject_id: uuid.UUID | None,
    settings: AttendanceSettings,
    actor_id: uuid.UUID | None,
    can_edit_late: bool,
    source: str = "teacher",
) -> dict[str, Any]:
    _check_period(settings, period)
    now = datetime.now(UTC)
    if on > now.astimezone(IST).date():
        raise ValidationFailed(
            "Attendance can't be taken for a future day", code="attendance.future"
        )
    if not year.start_date <= on <= year.end_date:
        raise ValidationFailed(
            "That day is outside the academic year", code="attendance.outside_year"
        )
    target = calendar.Target(class_id=section.class_id, section_id=section.id)
    if not await calendar.is_working_day(db, year, on, target):
        raise Conflict(
            "The calendar says the school is closed that day", code="attendance.not_working_day"
        )
    late = window_closed(on, settings, now)
    if late and not can_edit_late:
        raise Forbidden(
            f"Attendance can be changed for {settings.edit_window_hours} hours after the day",
            code="attendance.edit_window",
        )
    seen: set[uuid.UUID] = set()
    for m in marks:
        if m.mark not in MARKS:
            raise ValidationFailed(f"Unknown mark {m.mark!r}", code="attendance.mark")
        if m.student_id in seen:
            raise ValidationFailed("A pupil is listed twice", code="attendance.duplicate")
        seen.add(m.student_id)
    people = await roster(db, section, on)
    ids = [s.id for s, _, _ in people]
    stray = seen - set(ids)
    if stray:
        raise ValidationFailed(
            "Some pupils are not in this section on that day",
            code="attendance.not_in_section",
            details={"student_ids": sorted(map(str, stray))},
        )
    session = await _session(db, section.id, on, period, lock=True)
    if session is None:
        if version != 0:
            raise Conflict(
                "This register was not taken yet; read it again",
                code="attendance.stale",
                details={"version": 0},
            )
        stmt = (
            insert(AttendanceSession)
            .values(
                id=uuid7(),
                org_id=section.org_id,
                school_id=section.school_id,
                year_id=year.id,
                section_id=section.id,
                on_date=on,
                period=period,
                subject_id=subject_id,
                taken_by=actor_id,
                taken_at=now,
                version=1,
                created_by=actor_id,
                updated_by=actor_id,
            )
            .on_conflict_do_nothing()
            .returning(AttendanceSession.id)
        )
        if (await db.execute(stmt)).scalar_one_or_none() is None:
            raise Conflict(
                "Someone else just took this register; read it again", code="attendance.stale"
            )
        session = await _session(db, section.id, on, period, lock=True)
        assert session is not None
    else:
        if session.voided_at is not None:
            raise Conflict("This register was voided and can't change", code="attendance.voided")
        if version != session.version:
            raise Conflict(
                "This register changed since you opened it; read it again",
                code="attendance.stale",
                details={"version": session.version},
            )
        session.version += 1
        session.updated_by = actor_id
        if subject_id:
            session.subject_id = subject_id
    given = {m.student_id: m for m in marks}
    on_leave = await leave_on(db, ids, on)
    rows: list[dict[str, Any]] = []
    for sid in ids:
        got = given.get(sid)
        mark = got.mark if got else ("LV" if sid in on_leave else "P")
        if mark == "A" and sid in on_leave:
            # approved leave stands: absent on a day of approved leave is leave, so a save
            # never undoes an approval or sends the absence message again
            mark = "LV"
        rows.append(
            {
                "id": uuid7(),
                "org_id": section.org_id,
                "school_id": section.school_id,
                "session_id": session.id,
                "student_id": sid,
                "mark": mark,
                "note": got.note if got else None,
                "source": source,
                "created_by": actor_id,
                "updated_by": actor_id,
            }
        )
    first = session.version == 1
    before: dict[uuid.UUID, str] = {}
    if not first:
        before = dict(
            (
                await db.execute(
                    select(AttendanceMark.student_id, AttendanceMark.mark).where(
                        AttendanceMark.session_id == session.id
                    )
                )
            ).all()
        )
    if rows:
        ins = insert(AttendanceMark).values(rows)
        await db.execute(
            ins.on_conflict_do_update(
                index_elements=["session_id", "student_id"],
                set_={
                    "mark": ins.excluded.mark,
                    "note": ins.excluded.note,
                    "source": ins.excluded.source,
                    "updated_by": ins.excluded.updated_by,
                    "updated_at": func.now(),
                },
            )
        )
    # Marks of pupils no longer on this day's roster stay: they are the record of that day.
    await db.flush()
    absent = [r["student_id"] for r in rows if r["mark"] == "A"]
    await _absence_events(db, section, on, ids, absent, settings)
    counts = {k: sum(1 for r in rows if r["mark"] == k) for k in MARKS}
    # Every save is recorded: the first with each pupil not marked present, later ones with
    # each mark that changed as [before, after]. Changes after the edit window say so.
    if first:
        action = "attendance.taken"
        marks_out: dict[str, Any] = {
            str(r["student_id"]): r["mark"] for r in rows if r["mark"] != "P"
        }
    else:
        action = "attendance.changed_late" if late else "attendance.changed"
        marks_out = {
            str(r["student_id"]): [before.get(r["student_id"]), r["mark"]]
            for r in rows
            if before.get(r["student_id"]) != r["mark"]
        }
    await audit(
        db,
        action,
        target_type="section",
        target_id=section.id,
        school_id=section.school_id,
        changes={
            "date": on.isoformat(),
            "period": period,
            "source": source,
            "late": late,
            "version": session.version,
            "counts": counts,
            "marks": marks_out,
        },
    )
    return {
        "session_id": str(session.id),
        "version": session.version,
        "counts": counts,
        "students": len(rows),
    }


async def _absence_events(
    db: AsyncSession,
    section: Section,
    on: date,
    ids: list[uuid.UUID],
    absent: list[uuid.UUID],
    settings: AttendanceSettings,
) -> None:
    """One student.absent per pupil per day; withdrawn if every register that day says
    otherwise."""
    if absent:
        new = (
            (
                await db.execute(
                    insert(AbsenceEvent)
                    .values(
                        [
                            {
                                "id": uuid7(),
                                "org_id": section.org_id,
                                "school_id": section.school_id,
                                "student_id": s,
                                "on_date": on,
                            }
                            for s in absent
                        ]
                    )
                    .on_conflict_do_nothing()
                    .returning(AbsenceEvent.student_id)
                )
            )
            .scalars()
            .all()
        )
        if settings.absence_alert:
            for sid in new:
                await emit(
                    db,
                    "student.absent",
                    {
                        "student_id": str(sid),
                        "school_id": str(section.school_id),
                        "date": on.isoformat(),
                    },
                )
    present = [s for s in ids if s not in set(absent)]
    if not present:
        return
    still_absent = (
        select(AttendanceMark.student_id)
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(
            AttendanceSession.on_date == on,
            AttendanceSession.voided_at.is_(None),
            AttendanceMark.mark == "A",
        )
    )
    gone = (
        (
            await db.execute(
                delete(AbsenceEvent)
                .where(
                    and_(
                        AbsenceEvent.on_date == on,
                        AbsenceEvent.student_id.in_(present),
                        AbsenceEvent.student_id.not_in(still_absent),
                    )
                )
                .returning(AbsenceEvent.student_id)
            )
        )
        .scalars()
        .all()
    )
    for sid in gone:
        await emit(
            db, "student.absence_withdrawn", {"student_id": str(sid), "date": on.isoformat()}
        )


async def void(
    db: AsyncSession,
    section: Section,
    on: date,
    period: int,
    reason: str,
    actor_id: uuid.UUID | None,
) -> AttendanceSession:
    """Voids a register taken by mistake. It stays on record but leaves every summary and
    report, and absence messages it caused are withdrawn where no other register that day
    says the pupil was absent."""
    session = await _session(db, section.id, on, period, lock=True)
    if session is None:
        raise NotFound(code="record.not_found")
    if session.voided_at is not None:
        raise Conflict("This register is already voided", code="attendance.voided")
    session.voided_at, session.voided_by, session.void_reason = datetime.now(UTC), actor_id, reason
    session.version += 1
    session.updated_by = actor_id
    await db.flush()
    absent = list(
        (
            await db.execute(
                select(AttendanceMark.student_id).where(
                    AttendanceMark.session_id == session.id, AttendanceMark.mark == "A"
                )
            )
        ).scalars()
    )
    if absent:
        still_absent = (
            select(AttendanceMark.student_id)
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .where(
                AttendanceSession.on_date == on,
                AttendanceSession.voided_at.is_(None),
                AttendanceMark.mark == "A",
            )
        )
        gone = (
            (
                await db.execute(
                    delete(AbsenceEvent)
                    .where(
                        AbsenceEvent.on_date == on,
                        AbsenceEvent.student_id.in_(absent),
                        AbsenceEvent.student_id.not_in(still_absent),
                    )
                    .returning(AbsenceEvent.student_id)
                )
            )
            .scalars()
            .all()
        )
        for sid in gone:
            await emit(
                db, "student.absence_withdrawn", {"student_id": str(sid), "date": on.isoformat()}
            )
    await audit(
        db,
        "attendance.register.voided",
        target_type="section",
        target_id=section.id,
        changes={"date": on.isoformat(), "period": period, "reason": reason},
    )
    return session
