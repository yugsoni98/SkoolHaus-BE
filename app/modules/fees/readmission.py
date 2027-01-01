"""Fees for a pupil who comes back after leaving.

When a pupil left, their unpaid invoices due after their last day were voided ("left
school"). When they come back their fee setup is carried over instead of being typed in
again:
- concessions: back in the same year, the year's concessions are still theirs, as they were
  (approved stays approved, a pending one still waits for its approval); back in a later
  year, each concession they had when they left is asked for again for the new year, so it
  is approved as any new request would be (straight away where the concession needs no
  approval);
- invoices: their new place is billed through the normal invoice run for that one pupil,
  for instalments due from the day they came back (so the mid-year joining rules hold), up
  to the latest instalment the school has billed that year (to anyone, or to them before
  they left) or today. Instalments due while
  they were away stay voided; invoices paid before they left stay paid and aren't billed
  again, and a one-time head they were billed before (the admission fee) isn't charged
  again;
- money on account from before pays the new invoices first, as after any invoice run.
All of it is audited and answered in the readmission's response.
"""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.modules.guard import module_on
from app.modules.academic.models import AcademicYear
from app.modules.audit.writer import audit
from app.modules.fees import invoices
from app.modules.fees.models import Concession, Invoice, Payment, StudentConcession
from app.modules.fees.settings import FeesSettings
from app.modules.people.matching import Return


async def _settings(db: AsyncSession, back: Return) -> FeesSettings:
    from app.modules.platform import settings_store

    registry = back.registry
    if registry is None:
        from app.core.config import get_settings
        from app.core.modules.registry import ModuleRegistry, discover

        registry = ModuleRegistry(discover(get_settings().enabled_modules))
    s: FeesSettings = await settings_store.read(
        db, registry, back.student.org_id, back.student.school_id, "fees"
    )
    return s


async def _credit(db: AsyncSession, student_id: uuid.UUID) -> int:
    left = await db.execute(
        select(func.coalesce(func.sum(Payment.unallocated), 0)).where(
            Payment.student_id == student_id, Payment.status == "cleared"
        )
    )
    return int(left.scalar_one())


async def _concessions(
    db: AsyncSession, back: Return, year: AcademicYear, settings: FeesSettings
) -> list[dict[str, Any]]:
    from app.modules.fees.concessions import RTE_CODE, apply_to_open

    student = back.student
    held = list(
        (
            await db.execute(
                select(StudentConcession, Concession)
                .join(Concession, Concession.id == StudentConcession.concession_id)
                .where(
                    StudentConcession.student_id == student.id,
                    StudentConcession.year_id == year.id,
                )
            )
        ).all()
    )
    out = [
        {"code": c.code, "name": c.name, "status": sc.status, "how": "kept"}
        for sc, c in held
        if sc.status in ("approved", "pending")
    ]
    if back.same_year or back.left_year_id is None:
        return out
    have = {c.id for _, c in held}
    before = await db.get(AcademicYear, back.left_year_id)
    earlier = (
        await db.execute(
            select(StudentConcession, Concession)
            .join(Concession, Concession.id == StudentConcession.concession_id)
            .where(
                StudentConcession.student_id == student.id,
                StudentConcession.year_id == back.left_year_id,
                StudentConcession.status.in_(("approved", "pending")),
            )
            .order_by(StudentConcession.created_at)
        )
    ).all()
    for old, c in earlier:
        if c.id in have or not c.active or c.code == RTE_CODE:
            continue
        row = StudentConcession(
            id=uuid7(),
            org_id=student.org_id,
            school_id=student.school_id,
            student_id=student.id,
            concession_id=c.id,
            year_id=year.id,
            reason=f"Back from {before.name if before else 'an earlier year'}: {old.reason}"[:300],
            status="pending" if c.needs_approval else "approved",
            created_by=back.actor_id,
        )
        db.add(row)
        await db.flush()
        await audit(
            db,
            "fees.concession.requested",
            target_type="student",
            target_id=student.id,
            changes={
                "concession": c.code,
                "reason": row.reason,
                "status": row.status,
                "carried_from_year": str(back.left_year_id),
            },
        )
        if row.status == "approved":
            await apply_to_open(db, row, back.actor_id, settings)
        out.append({"code": c.code, "name": c.name, "status": row.status, "how": "requested"})
    return out


async def carry_over(db: AsyncSession, back: Return) -> dict[str, Any] | None:
    """The readmission hook: set a returning pupil's fees up again and say what was done."""
    student = back.student
    if not await module_on(db, student.school_id, "fees"):
        return None
    year = await db.get(AcademicYear, back.enrolment.year_id)
    assert year is not None
    settings = await _settings(db, back)
    concessions = await _concessions(db, back, year, settings)

    def live(*where: Any) -> Any:
        return select(Invoice).where(
            Invoice.student_id == student.id, Invoice.status != "cancelled", *where
        )

    had = {i.id for i in (await db.execute(live(Invoice.year_id == year.id))).scalars()}
    # Bring them level with their class, or with what they were billed before they left:
    # every instalment billed so far this year to anyone, or to them.
    billed_to = (
        await db.execute(
            select(func.max(Invoice.due_on)).where(
                Invoice.year_id == year.id,
                Invoice.structure_id.is_not(None),
                (Invoice.status != "cancelled") | (Invoice.student_id == student.id),
            )
        )
    ).scalar_one_or_none()
    up_to = max(school_today(), billed_to) if billed_to else school_today()
    credit = await _credit(db, student.id)
    await invoices.generate(db, year, up_to, False, settings, back.actor_id, student.id)
    rows = list(
        (await db.execute(live(Invoice.year_id == year.id).order_by(Invoice.due_on))).scalars()
    )
    new = [r for r in rows if r.id not in had]
    away = (
        await db.execute(
            select(func.count()).where(
                Invoice.student_id == student.id,
                Invoice.year_id == year.id,
                Invoice.status == "cancelled",
                Invoice.void_reason == invoices.LEFT_SCHOOL,
                Invoice.due_on < back.back_on,
            )
        )
    ).scalar_one()
    out: dict[str, Any] = {
        "concessions": concessions,
        "invoices": [
            {
                "id": str(r.id),
                "number": r.number,
                "label": r.label,
                "due_on": r.due_on.isoformat(),
                "amount": r.gross - r.concession,
                "due": r.due,
                "status": r.status,
            }
            for r in new
        ],
        "paid_before_leaving": [
            r.number for r in rows if r.id in had and r.status in ("paid", "part_paid")
        ],
        "not_billed_while_away": int(away),
        "credit_used": credit - await _credit(db, student.id),
        "billed_up_to": up_to.isoformat(),
    }
    await audit(
        db,
        "fees.readmission.carried_over",
        target_type="student",
        target_id=student.id,
        changes={
            "year_id": str(year.id),
            "back_on": back.back_on.isoformat(),
            "concessions": [f"{c['code']}:{c['how']}:{c['status']}" for c in concessions],
            "invoices": [r.number for r in new],
            "credit_used": out["credit_used"],
        },
    )
    return out
