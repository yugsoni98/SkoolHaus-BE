"""Leave for pupils: a parent or the office asks, the class teacher or office decides.
Approved leave turns absences on those days into leave, so they stop counting as
unauthorised and the absence messages are withdrawn."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.modules.attendance.models import (
    AbsenceEvent,
    AttendanceMark,
    AttendanceSession,
    LeaveRequest,
)
from app.modules.audit.writer import audit
from app.modules.people.models import Enrolment, PersonDocument, Student

KINDS = ("medical", "family", "bereavement", "sports", "other")
MAX_DAYS = 60


async def ask(
    db: AsyncSession,
    student: Student,
    start: date,
    end: date,
    kind: str,
    reason: str,
    document_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    today: date,
) -> LeaveRequest:
    if kind not in KINDS:
        raise ValidationFailed("Unknown kind of leave", code="attendance.leave_kind")
    if end < start or (end - start).days >= MAX_DAYS:
        raise ValidationFailed(
            f"Leave runs from one day to {MAX_DAYS} days", code="attendance.leave_dates"
        )
    if start < today - timedelta(days=30):
        raise ValidationFailed(
            "Leave can start at most 30 days back", code="attendance.leave_dates"
        )
    if document_id is not None:
        doc = await db.get(PersonDocument, document_id)
        if doc is None or doc.subject_type != "student" or doc.subject_id != student.id:
            raise NotFound(code="record.not_found")
    overlap = (
        await db.execute(
            select(LeaveRequest.id).where(
                LeaveRequest.student_id == student.id,
                LeaveRequest.status.in_(("pending", "approved")),
                LeaveRequest.from_date <= end,
                LeaveRequest.to_date >= start,
            )
        )
    ).first()
    if overlap is not None:
        raise Conflict(
            "Leave is already asked for some of these days", code="attendance.leave_overlap"
        )
    row = LeaveRequest(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        from_date=start,
        to_date=end,
        kind=kind,
        reason=reason,
        document_id=document_id,
        status="pending",
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "attendance.leave.requested",
        target_type="student",
        target_id=student.id,
        school_id=student.school_id,
        changes={
            "leave_id": str(row.id),
            "from": start.isoformat(),
            "to": end.isoformat(),
            "kind": kind,
            "document_id": str(document_id) if document_id else None,
        },
    )
    await emit(
        db, "attendance.leave_requested", {"leave_id": str(row.id), "student_id": str(student.id)}
    )
    return row


async def decide(
    db: AsyncSession,
    row: LeaveRequest,
    approve: bool,
    note: str | None,
    actor_id: uuid.UUID | None,
) -> LeaveRequest:
    if row.status != "pending":
        raise Conflict("This leave was already decided", code="attendance.leave_decided")
    if actor_id is not None and row.created_by == actor_id:
        raise Forbidden("Someone else decides leave you asked for", code="attendance.self_approve")
    row.status = "approved" if approve else "rejected"
    row.decided_by = actor_id
    row.decided_at = datetime.now(UTC)
    row.decision_note = note
    await db.flush()
    changed = 0
    if approve and row.student_id is not None:
        sessions = select(AttendanceSession.id).where(
            AttendanceSession.on_date >= row.from_date,
            AttendanceSession.on_date <= row.to_date,
        )
        res = await db.execute(
            update(AttendanceMark)
            .where(
                AttendanceMark.student_id == row.student_id,
                AttendanceMark.session_id.in_(sessions),
                AttendanceMark.mark == "A",
            )
            .values(mark="LV", source="leave", updated_by=actor_id)
        )
        changed = res.rowcount or 0  # type: ignore[attr-defined]
        gone = (
            (
                await db.execute(
                    delete(AbsenceEvent)
                    .where(
                        AbsenceEvent.student_id == row.student_id,
                        AbsenceEvent.on_date >= row.from_date,
                        AbsenceEvent.on_date <= row.to_date,
                    )
                    .returning(AbsenceEvent.on_date)
                )
            )
            .scalars()
            .all()
        )
        for d in gone:
            await emit(
                db,
                "student.absence_withdrawn",
                {"student_id": str(row.student_id), "date": d.isoformat()},
            )
    bumped = await _bump_registers(db, row) if row.student_id is not None else 0
    await audit(
        db,
        f"attendance.leave.{row.status}",
        target_type="student",
        target_id=row.student_id,
        changes={
            "from": str(row.from_date),
            "to": str(row.to_date),
            "marks_changed": changed,
            "registers": bumped,
        },
    )
    return row


async def _bump_registers(db: AsyncSession, row: LeaveRequest) -> int:
    """A decision changes the registers of the pupil's sections on those days, so each
    gets a new version: a teacher's save read before the decision is refused as stale,
    and offline phones fetch the change."""
    sections: set[uuid.UUID] = set()
    for e in (
        await db.execute(select(Enrolment).where(Enrolment.student_id == row.student_id))
    ).scalars():
        sections.add(e.section_id)
        for h in e.section_history or []:
            sections |= {uuid.UUID(str(h[k])) for k in ("from", "to") if h.get(k)}
    marked = select(AttendanceMark.session_id).where(AttendanceMark.student_id == row.student_id)
    res = await db.execute(
        update(AttendanceSession)
        .where(
            AttendanceSession.on_date >= row.from_date,
            AttendanceSession.on_date <= row.to_date,
            or_(
                AttendanceSession.section_id.in_(sections),
                AttendanceSession.id.in_(marked),
            ),
        )
        .values(version=AttendanceSession.version + 1, updated_at=func.now())
    )
    return res.rowcount or 0  # type: ignore[attr-defined]


async def cancel(db: AsyncSession, row: LeaveRequest, actor_id: uuid.UUID | None) -> None:
    if row.status != "pending":
        raise Conflict(
            "Only leave not yet decided can be withdrawn", code="attendance.leave_decided"
        )
    row.status = "withdrawn"
    row.updated_by = actor_id
    await db.flush()


def leave_out(r: LeaveRequest) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "student_id": str(r.student_id) if r.student_id else None,
        "staff_id": str(r.staff_id) if r.staff_id else None,
        "from": r.from_date.isoformat(),
        "to": r.to_date.isoformat(),
        "kind": r.kind,
        "reason": r.reason,
        "document_id": str(r.document_id) if r.document_id else None,
        "status": r.status,
        "decision_note": r.decision_note,
    }
