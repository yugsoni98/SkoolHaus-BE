"""Concessions: defined once per school, granted per student and year, approved by someone
other than the person who asked. Students on an RTE seat get the RTE waiver without asking."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, Forbidden, NotFound
from app.modules.audit.writer import audit
from app.modules.fees.models import Concession, StudentConcession
from app.modules.fees.schemas import ConcessionIn, StudentConcessionIn
from app.modules.people.models import Enrolment, Student

RTE_CODE = "RTE"


async def add(
    db: AsyncSession, org_id: uuid.UUID, body: ConcessionIn, actor_id: uuid.UUID | None
) -> Concession:
    if body.kind == "percent" and body.value > 100:
        raise Conflict("A percent concession is at most 100", code="fees.concession_value")
    row = Concession(
        id=uuid7(),
        org_id=org_id,
        school_id=body.school_id,
        code=body.code,
        name=body.name,
        kind=body.kind,
        value=body.value,
        head_kinds=list(body.head_kinds),
        needs_approval=body.needs_approval,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("A concession with that code exists", code="fees.concession_exists") from exc
    await audit(db, "fees.concession.created", target_type="concession", target_id=row.id)
    return row


async def rte(
    db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID, heads: list[str]
) -> Concession:
    row = (
        await db.execute(
            select(Concession).where(Concession.school_id == school_id, Concession.code == RTE_CODE)
        )
    ).scalar_one_or_none()
    if row is None:
        row = Concession(
            id=uuid7(),
            org_id=org_id,
            school_id=school_id,
            code=RTE_CODE,
            name="RTE 12(1)(c) free seat",
            kind="percent",
            value=100,
            head_kinds=heads,
            needs_approval=False,
        )
        db.add(row)
        await db.flush()
    return row


async def request(
    db: AsyncSession, body: StudentConcessionIn, actor_id: uuid.UUID | None
) -> StudentConcession:
    student = await db.get(Student, body.student_id)
    c = await db.get(Concession, body.concession_id)
    if student is None or c is None or c.school_id != student.school_id or not c.active:
        raise NotFound(code="record.not_found")
    row = StudentConcession(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        concession_id=c.id,
        year_id=body.year_id,
        reason=body.reason,
        status="pending" if c.needs_approval else "approved",
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "This concession is already asked for this year", code="fees.concession_exists"
        ) from exc
    await audit(
        db,
        "fees.concession.requested",
        target_type="student",
        target_id=student.id,
        changes={"concession": c.code, "reason": body.reason, "status": row.status},
    )
    return row


async def decide(
    db: AsyncSession,
    row: StudentConcession,
    approve: bool,
    note: str | None,
    actor_id: uuid.UUID | None,
    two_people: bool,
) -> StudentConcession:
    if row.status != "pending":
        raise Conflict("Already decided", code="fees.concession_decided")
    if two_people and row.created_by == actor_id:
        raise Forbidden(
            "Someone else must approve a concession you asked for", code="fees.concession_self"
        )
    row.status = "approved" if approve else "rejected"
    row.decided_by, row.decision_note = actor_id, note
    await db.flush()
    await audit(
        db,
        f"fees.concession.{row.status}",
        target_type="student",
        target_id=row.student_id,
        changes={"note": note},
    )
    return row


async def for_student(
    db: AsyncSession,
    student_id: uuid.UUID,
    year_id: uuid.UUID,
    school_id: uuid.UUID,
    org_id: uuid.UUID,
    rte_heads: list[str],
) -> list[Concession]:
    rows = list(
        (
            await db.execute(
                select(Concession)
                .join(StudentConcession, StudentConcession.concession_id == Concession.id)
                .where(
                    StudentConcession.student_id == student_id,
                    StudentConcession.year_id == year_id,
                    StudentConcession.status == "approved",
                )
            )
        ).scalars()
    )
    on_rte = (
        await db.execute(
            select(Enrolment.rte).where(
                Enrolment.student_id == student_id, Enrolment.year_id == year_id
            )
        )
    ).scalar_one_or_none()
    if on_rte and not any(c.code == RTE_CODE for c in rows):
        rows.append(await rte(db, org_id, school_id, rte_heads))
    return rows


def apply(
    gross: int, head_kind: str, concessions: list[Concession], instalment_share: int = 100
) -> tuple[int, list[tuple[str, int]]]:
    """Net amount and the concession taken off, per concession; never below zero."""
    taken: list[tuple[str, int]] = []
    left = gross
    for c in sorted(concessions, key=lambda c: (c.kind != "percent", c.code)):
        if head_kind not in c.head_kinds or left == 0:
            continue
        off = (
            left * c.value // 100
            if c.kind == "percent"
            else min(left, c.value * instalment_share // 100)
        )
        off = min(off, left)
        if off:
            taken.append((c.code, off))
            left -= off
    return left, taken


def out(row: StudentConcession) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "student_id": str(row.student_id),
        "concession_id": str(row.concession_id),
        "year_id": str(row.year_id),
        "status": row.status,
        "reason": row.reason,
        "decision_note": row.decision_note,
    }
