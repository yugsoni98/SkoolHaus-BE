"""Staff attendance: one row per person per day, from the punch machine or set by HR, and
staff leave that HR decides."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, Forbidden, ValidationFailed
from app.modules.attendance.models import LeaveRequest, StaffDay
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


async def from_punch(
    db: AsyncSession, staff: StaffProfile, at: datetime, half_day_hours: float, local: date
) -> None:
    """First punch is in, the latest is out. HR's own entry for the day stays as set."""
    row = (
        await db.execute(
            select(StaffDay)
            .where(StaffDay.staff_id == staff.id, StaffDay.on_date == local)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        await db.execute(
            insert(StaffDay)
            .values(
                id=uuid7(),
                org_id=staff.org_id,
                school_id=staff.main_school_id,
                staff_id=staff.id,
                on_date=local,
                first_in=at,
                last_out=None,
                status="present",
                source="device",
            )
            .on_conflict_do_nothing()
        )
        return
    if row.source == "manual":
        return
    if row.first_in is None or at < row.first_in:
        row.first_in, at = at, row.first_in or at
    if at != row.first_in and (row.last_out is None or at > row.last_out):
        row.last_out = at
    if row.first_in and row.last_out:
        hours = (row.last_out - row.first_in).total_seconds() / 3600
        row.status = "half_day" if hours < half_day_hours else "present"
    await db.flush()


async def day_list(db: AsyncSession, school_id: uuid.UUID, on: date) -> list[dict[str, Any]]:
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
    out = []
    for s, p in staff:
        d = days.get(s.id)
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
) -> LeaveRequest:
    if row.status != "pending":
        raise Conflict("This leave was already decided", code="attendance.leave_decided")
    staff = await db.get(StaffProfile, row.staff_id)
    assert staff is not None
    if actor_id in (row.created_by, staff.account_id):
        raise Forbidden("Someone else decides this leave", code="attendance.self_approve")
    row.status = "approved" if approve else "rejected"
    row.decided_by, row.decided_at, row.decision_note = actor_id, datetime.now(UTC), note
    if approve:
        d = row.from_date
        while d <= row.to_date:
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
                    set_={"status": "leave", "source": "manual"},
                )
            )
            d += timedelta(days=1)
    await db.flush()
    await audit(
        db,
        f"attendance.staff_leave.{row.status}",
        target_type="staff",
        target_id=staff.id,
        changes={"from": str(row.from_date), "to": str(row.to_date)},
    )
    return row
