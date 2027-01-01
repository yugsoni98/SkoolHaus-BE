"""/api/v1/me/attendance: a parent's or pupil's own attendance, and asking for leave."""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.modules.guard import module_on
from app.modules.access.actor import Actor, CurrentActor, not_during_support, self_only
from app.modules.attendance import leave, sheet
from app.modules.attendance.models import LeaveRequest
from app.modules.identity.models import Person
from app.modules.people import students
from app.modules.people.models import Student
from app.modules.people.visibility import own_student_ids

router = APIRouter()


async def mine(db: TenantDB, actor: Actor) -> list[tuple[Student, Person]]:
    """A guardian's children, or a pupil's own record, where attendance is switched on."""
    rows = (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .where(Student.id.in_(own_student_ids(actor)))
            .order_by(Person.birth_date)
        )
    ).all()
    return [(s, p) for s, p in rows if await module_on(db, s.school_id, "attendance")]


class MyLeaveIn(BaseModel):
    student_id: uuid.UUID
    from_date: date
    to_date: date
    kind: str = Field(pattern="^(medical|family|bereavement|sports|other)$")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/attendance/leave", status_code=201, dependencies=[self_only()])
async def ask_leave(body: MyLeaveIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    kids = {s.id: s for s, _ in await mine(db, actor)}
    student = kids.get(body.student_id)
    if student is None:
        raise NotFound(code="record.not_found")
    row = await leave.ask(
        db,
        student,
        body.from_date,
        body.to_date,
        body.kind,
        body.reason,
        None,
        actor.account_id,
        sheet.today(),
    )
    return leave.leave_out(row)


@router.delete("/attendance/leave/{leave_id}", status_code=204, dependencies=[self_only()])
async def withdraw_leave(leave_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> None:
    row = await db.get(LeaveRequest, leave_id)
    if row is None or row.created_by != actor.account_id:
        raise NotFound(code="record.not_found")
    await leave.cancel(db, row, actor.account_id)


__all__ = ["router", "students"]


@router.get("/attendance", dependencies=[self_only()])
async def my_attendance(request: Request, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    from datetime import timedelta

    from app.modules.academic.models import AcademicYear
    from app.modules.attendance import summary
    from app.modules.attendance.models import AttendanceMark, AttendanceSession
    from app.modules.attendance.settings import AttendanceSettings
    from app.modules.people.students import current_enrolment
    from app.modules.platform import settings_store

    items = []
    for s, p in await mine(db, actor):
        enrolment = await current_enrolment(db, s.id)
        year = await db.get(AcademicYear, enrolment.year_id) if enrolment else None
        if year is None:
            continue
        cfg: AttendanceSettings = await settings_store.read(
            db, request.app.state.registry, actor.org_id, s.school_id, "attendance"
        )
        today = sheet.today()
        t = (await summary.tallies(db, year, today, cfg, [s.id])).get(s.id, summary.Tally())
        recent = (
            await db.execute(
                select(AttendanceSession.on_date, AttendanceSession.period, AttendanceMark.mark)
                .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
                .where(
                    AttendanceMark.student_id == s.id,
                    AttendanceSession.on_date >= today - timedelta(days=30),
                    AttendanceSession.voided_at.is_(None),
                )
                .order_by(AttendanceSession.on_date.desc(), AttendanceSession.period)
            )
        ).all()
        leaves = (
            await db.execute(
                select(LeaveRequest)
                .where(LeaveRequest.student_id == s.id)
                .order_by(LeaveRequest.from_date.desc())
                .limit(10)
            )
        ).scalars()
        items.append(
            {
                "student_id": str(s.id),
                "name": students.full_name(p),
                "summary": t.out(cfg),
                "recent": [
                    {"date": d.isoformat(), "period": per, "mark": m} for d, per, m in recent
                ],
                "leave": [leave.leave_out(x) for x in leaves],
            }
        )
    return {"items": items}


class MyStaffLeaveIn(BaseModel):
    from_date: date
    to_date: date
    kind: str = Field(pattern="^(casual|sick|earned|maternity|duty|other)$")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/attendance/staff-leave", status_code=201, dependencies=[self_only()])
async def my_staff_leave(body: MyStaffLeaveIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A staff member asks for their own leave; HR decides."""
    from app.modules.attendance import staffdays
    from app.modules.people.models import StaffProfile

    not_during_support(actor)
    staff = (
        await db.execute(select(StaffProfile).where(StaffProfile.account_id == actor.account_id))
    ).scalar_one_or_none()
    if staff is None or not await module_on(db, staff.main_school_id, "attendance"):
        raise NotFound(code="record.not_found")
    row = await staffdays.ask_leave(
        db, staff, body.from_date, body.to_date, body.kind, body.reason, actor.account_id
    )
    return leave.leave_out(row)


@router.get("/attendance/staff-leave", dependencies=[self_only()])
async def my_staff_leave_list(actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A staff member's own leave requests, newest first."""
    from app.modules.people.models import StaffProfile

    staff = (
        await db.execute(select(StaffProfile).where(StaffProfile.account_id == actor.account_id))
    ).scalar_one_or_none()
    if staff is None or not await module_on(db, staff.main_school_id, "attendance"):
        return {"items": []}
    rows = (
        await db.execute(
            select(LeaveRequest)
            .where(LeaveRequest.staff_id == staff.id)
            .order_by(LeaveRequest.from_date.desc())
            .limit(20)
        )
    ).scalars()
    return {"items": [leave.leave_out(x) for x in rows]}
