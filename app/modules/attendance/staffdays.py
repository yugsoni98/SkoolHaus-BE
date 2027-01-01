"""Staff attendance: one row per person per day, from the punch machine or set by HR, and
staff leave that HR decides."""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import SCHOOL_TZ, school_today
from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, Forbidden, ValidationFailed
from app.modules.attendance.models import DevicePunch, LeaveRequest, StaffDay
from app.modules.attendance.settings import AttendanceSettings
from app.modules.audit.writer import audit
from app.modules.identity.models import Person, UserAccount
from app.modules.people.models import StaffProfile
from app.modules.people.students import full_name

STATUSES = ("present", "absent", "half_day", "leave", "on_duty")


async def set_day(
    db: AsyncSession,
    staff: StaffProfile,
    on: date,
    status: str,
    note: str | None,
    actor_id: uuid.UUID | None,
) -> StaffDay:
    if status not in STATUSES:
        raise ValidationFailed("Unknown status", code="attendance.staff_status")
    row = (
        await db.execute(
            select(StaffDay).where(StaffDay.staff_id == staff.id, StaffDay.on_date == on)
        )
    ).scalar_one_or_none()
    before = row.status if row else None
    if row is None:
        row = StaffDay(
            id=uuid7(),
            org_id=staff.org_id,
            school_id=staff.main_school_id,
            staff_id=staff.id,
            on_date=on,
            status=status,
            source="manual",
            created_by=actor_id,
        )
        db.add(row)
    row.status = status
    row.note = note
    row.source = "manual"
    row.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "attendance.staff_day.set",
        target_type="staff",
        target_id=staff.id,
        changes={"date": on.isoformat(), "from": before, "to": status},
    )
    return row


PRESENT = ("present", "half_day", "on_duty")


def day_bounds(on: date) -> tuple[datetime, datetime]:
    """The school's calendar day as a span of moments."""
    first = datetime.combine(on, time(0), tzinfo=SCHOOL_TZ)
    return first, first + timedelta(days=1)


def one_punch_per_tap(moments: list[datetime], window_minutes: int) -> list[datetime]:
    """Taps close together are one punch: a tap within the window of the one before it is
    dropped, so a person who presses twice at the gate isn't counted as in and out."""
    out: list[datetime] = []
    last: datetime | None = None
    for m in sorted(moments):
        if last is None or (m - last) > timedelta(minutes=window_minutes):
            out.append(m)
        last = m
    return out


async def rebuild_day(
    db: AsyncSession, staff: StaffProfile, on: date, settings: AttendanceSettings
) -> None:
    """Works out a machine-made staff day again from every counted punch of that day. The
    first punch is in and the last is out; a lone punch is an in with no out yet. HR's own
    entry for the day stays as set."""
    row = (
        await db.execute(
            select(StaffDay)
            .where(StaffDay.staff_id == staff.id, StaffDay.on_date == on)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is not None and row.source == "manual":
        return
    first, last = day_bounds(on)
    moments = list(
        (
            await db.execute(
                select(DevicePunch.punched_at).where(
                    DevicePunch.staff_id == staff.id,
                    DevicePunch.flag.is_(None),
                    DevicePunch.punched_at >= first,
                    DevicePunch.punched_at < last,
                )
            )
        ).scalars()
    )
    taps = one_punch_per_tap(moments, settings.punch_double_tap_minutes)
    if not taps:
        if row is not None:  # the punches went to someone else
            await db.delete(row)
            await db.flush()
        return
    first_in, last_out = taps[0], (taps[-1] if len(taps) > 1 else None)
    status = "present"
    if last_out is not None:
        hours = (last_out - first_in).total_seconds() / 3600
        status = "half_day" if hours < settings.staff_half_day_hours else "present"
    if row is None:
        await db.execute(
            insert(StaffDay)
            .values(
                id=uuid7(),
                org_id=staff.org_id,
                school_id=staff.main_school_id,
                staff_id=staff.id,
                on_date=on,
                first_in=first_in,
                last_out=last_out,
                status=status,
                source="device",
            )
            .on_conflict_do_nothing()
        )
        return
    row.first_in, row.last_out, row.status = first_in, last_out, status
    await db.flush()


async def school_off_days(
    db: AsyncSession, school_id: uuid.UUID, start: date, end: date
) -> dict[date, str]:
    """Days between start and end when the whole school is closed: its weekly offs and
    off Saturdays, and holidays and vacations on the calendar that cover every class."""
    from app.modules.academic import calendar
    from app.modules.academic.models import AcademicYear
    from app.modules.platform.models import School

    school = await db.get(School, school_id)
    if school is None:
        return {}
    years = list(
        (
            await db.execute(
                select(AcademicYear).where(
                    AcademicYear.school_id == school_id,
                    AcademicYear.start_date <= end,
                    AcademicYear.end_date >= start,
                )
            )
        ).scalars()
    )
    entries = []
    for y in years:
        entries += await calendar.entries_between(db, y.id, start, end)
    whole = calendar.Target()
    out: dict[date, str] = {}
    d = start
    while d <= end:
        working, reason = calendar.week_rule(school, d)
        todays = [
            e for e in entries if e.start_date <= d <= e.end_date and calendar.applies(e, whole)
        ]
        off = next((e for e in todays if e.kind in calendar.OFF_KINDS), None)
        if off is not None:
            working, reason = False, off.kind
        if any(e.kind == "working_day" for e in todays):
            working = True
        if not working:
            out[d] = reason or "closed"
        d += timedelta(days=1)
    return out


async def day_list(
    db: AsyncSession, school_id: uuid.UUID, on: date, settings: AttendanceSettings
) -> list[dict[str, Any]]:
    staff = (
        await db.execute(
            select(StaffProfile, Person)
            .join(UserAccount, UserAccount.id == StaffProfile.account_id)
            .join(Person, Person.id == UserAccount.person_id)
            .where(
                StaffProfile.main_school_id == school_id,
                StaffProfile.joined_on <= on,
                StaffProfile.status != "left",
            )
            .order_by(Person.first_name)
        )
    ).all()
    days = {
        d.staff_id: d
        for d in (
            await db.execute(
                select(StaffDay).where(StaffDay.school_id == school_id, StaffDay.on_date == on)
            )
        ).scalars()
    }
    first, last = day_bounds(on)
    punches: dict[uuid.UUID, list[datetime]] = {}
    ignored: dict[uuid.UUID, int] = {}
    for sid, at, flag in (
        await db.execute(
            select(DevicePunch.staff_id, DevicePunch.punched_at, DevicePunch.flag).where(
                DevicePunch.school_id == school_id,
                DevicePunch.staff_id.is_not(None),
                DevicePunch.punched_at >= first,
                DevicePunch.punched_at < last,
            )
        )
    ).all():
        if sid is None:
            continue
        if flag:
            ignored[sid] = ignored.get(sid, 0) + 1
        else:
            punches.setdefault(sid, []).append(at)
    on_leave = set(
        (
            await db.execute(
                select(LeaveRequest.staff_id).where(
                    LeaveRequest.school_id == school_id,
                    LeaveRequest.staff_id.is_not(None),
                    LeaveRequest.status == "approved",
                    LeaveRequest.from_date <= on,
                    LeaveRequest.to_date >= on,
                )
            )
        ).scalars()
    )
    starts = datetime.combine(on, time.fromisoformat(settings.staff_day_starts), tzinfo=SCHOOL_TZ)
    out = []
    for s, p in staff:
        d = days.get(s.id)
        taps = one_punch_per_tap(punches.get(s.id, []), settings.punch_double_tap_minutes)
        flags: list[str] = []
        late_minutes = None
        if d is not None:
            if d.first_in and not d.last_out and d.source == "device" and on < school_today():
                flags.append("missing_out")
            if d.first_in and d.status in PRESENT:
                after = (d.first_in - starts).total_seconds() / 60
                if after > settings.staff_late_grace_minutes:
                    late_minutes = int(after)
                    flags.append("late")
            if (d.status in PRESENT and s.id in on_leave) or (d.status == "leave" and taps):
                flags.append("leave_clash")
        if ignored.get(s.id):
            flags.append("clock")
        out.append(
            {
                "staff_id": str(s.id),
                "name": full_name(p),
                "employee_code": s.employee_code,
                "status": d.status if d else "unmarked",
                "first_in": d.first_in.isoformat() if d and d.first_in else None,
                "last_out": d.last_out.isoformat() if d and d.last_out else None,
                "source": d.source if d else None,
                "note": d.note if d else None,
                "flags": flags,
                "late_minutes": late_minutes,
                "punches": len(taps),
                "ignored_punches": ignored.get(s.id, 0),
            }
        )
    return out


async def ask_leave(
    db: AsyncSession,
    staff: StaffProfile,
    start: date,
    end: date,
    kind: str,
    reason: str,
    actor_id: uuid.UUID | None,
) -> LeaveRequest:
    if end < start or (end - start).days >= 60:
        raise ValidationFailed("Leave runs from one day to 60 days", code="attendance.leave_dates")
    clash = (
        await db.execute(
            select(LeaveRequest.id).where(
                LeaveRequest.staff_id == staff.id,
                LeaveRequest.status.in_(("pending", "approved")),
                LeaveRequest.from_date <= end,
                LeaveRequest.to_date >= start,
            )
        )
    ).first()
    if clash:
        raise Conflict(
            "Leave is already asked for some of these days", code="attendance.leave_overlap"
        )
    row = LeaveRequest(
        id=uuid7(),
        org_id=staff.org_id,
        school_id=staff.main_school_id,
        staff_id=staff.id,
        from_date=start,
        to_date=end,
        kind=kind,
        reason=reason,
        status="pending",
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "attendance.staff_leave.requested",
        target_type="staff",
        target_id=staff.id,
        school_id=staff.main_school_id,
        changes={
            "leave_id": str(row.id),
            "from": start.isoformat(),
            "to": end.isoformat(),
            "kind": kind,
        },
    )
    return row


async def decide_leave(
    db: AsyncSession,
    row: LeaveRequest,
    approve: bool,
    note: str | None,
    actor_id: uuid.UUID | None,
) -> tuple[LeaveRequest, dict[str, Any]]:
    """Approved leave is written on the days the school is open. A weekly off or holiday
    inside the leave stays as it is, and so does a day the person was punched in or marked
    present: that day is reported as a clash for HR to settle."""
    if row.status != "pending":
        raise Conflict("This leave was already decided", code="attendance.leave_decided")
    staff = await db.get(StaffProfile, row.staff_id)
    assert staff is not None
    if actor_id in (row.created_by, staff.account_id):
        raise Forbidden("Someone else decides this leave", code="attendance.self_approve")
    row.status = "approved" if approve else "rejected"
    row.decided_by, row.decided_at, row.decision_note = actor_id, datetime.now(UTC), note
    kept: list[str] = []
    off: dict[date, str] = {}
    marked = 0
    if approve:
        off = await school_off_days(db, staff.main_school_id, row.from_date, row.to_date)
        present = {
            d.on_date: d
            for d in (
                await db.execute(
                    select(StaffDay).where(
                        StaffDay.staff_id == staff.id,
                        StaffDay.on_date >= row.from_date,
                        StaffDay.on_date <= row.to_date,
                        StaffDay.status.in_(PRESENT),
                    )
                )
            ).scalars()
        }
        d = row.from_date
        while d <= row.to_date:
            if d in off:
                d += timedelta(days=1)
                continue
            if d in present:
                # a day they were punched in or marked present stays so; HR sees the clash
                kept.append(d.isoformat())
                d += timedelta(days=1)
                continue
            await db.execute(
                insert(StaffDay)
                .values(
                    id=uuid7(),
                    org_id=staff.org_id,
                    school_id=staff.main_school_id,
                    staff_id=staff.id,
                    on_date=d,
                    status="leave",
                    source="manual",
                    note=f"Leave: {row.kind}",
                    created_by=actor_id,
                )
                .on_conflict_do_update(
                    index_elements=["staff_id", "on_date"],
                    set_={"status": "leave", "source": "manual", "note": f"Leave: {row.kind}"},
                )
            )
            marked += 1
            d += timedelta(days=1)
    row_info = {
        "days_marked": marked,
        "days_off": sorted(x.isoformat() for x in off),
        "clashes": kept,
    }
    await db.flush()
    await audit(
        db,
        f"attendance.staff_leave.{row.status}",
        target_type="staff",
        target_id=staff.id,
        changes={"from": str(row.from_date), "to": str(row.to_date), **row_info},
    )
    return row, row_info
