"""Year end: dues still open are carried into the next academic year, and the TC check.

Carrying forward doesn't move money or make new invoices. The old invoices stay open and
are marked as brought into the new year, so the new year's account, reports and the
oldest-first allocation all see them, and the ledger is untouched."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import Conflict
from app.core.modules.guard import module_on
from app.modules.academic.models import AcademicYear
from app.modules.audit.writer import audit
from app.modules.fees.models import Invoice
from app.modules.people.models import Student

OPEN = ("open", "part_paid")


async def carry_forward(
    db: AsyncSession, old: AcademicYear, new: AcademicYear, dry_run: bool
) -> dict[str, Any]:
    if new.school_id != old.school_id or new.start_date <= old.start_date:
        raise Conflict(
            "Dues move only into a later year of the same school", code="fees.carry_target"
        )
    rows = (
        (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.year_id == old.id,
                    Invoice.status.in_(OPEN),
                    Invoice.carried_to_year_id.is_(None),
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    already = (
        await db.execute(
            select(func.count()).where(
                Invoice.year_id == old.id, Invoice.carried_to_year_id == new.id
            )
        )
    ).scalar_one()
    out = {
        "dry_run": dry_run,
        "invoices": len(rows),
        "students": len({r.student_id for r in rows}),
        "amount": sum(r.due for r in rows),
        "already_carried": already,
    }
    if dry_run or not rows:
        return out
    for r in rows:
        r.carried_to_year_id = new.id
    await db.flush()
    await audit(
        db,
        "fees.dues.carried",
        target_type="academic_year",
        target_id=new.id,
        changes={"from": str(old.id), "invoices": len(rows), "amount": out["amount"]},
    )
    return out


async def open_dues(db: AsyncSession, student: Student) -> int | None:
    """What a student still owes in this school; None where fees are switched off."""
    if not await module_on(db, student.school_id, "fees"):
        return None
    rows = (
        (
            await db.execute(
                select(Invoice).where(Invoice.student_id == student.id, Invoice.status.in_(OPEN))
            )
        )
        .scalars()
        .all()
    )
    return sum(r.due for r in rows)


def register() -> None:
    from app.modules.fees.invoices import void_after_leaving
    from app.modules.people import leaving

    if open_dues not in leaving.DUES_CHECKS:
        leaving.DUES_CHECKS.append(open_dues)
    if void_after_leaving not in leaving.LEAVE_HOOKS:
        leaving.LEAVE_HOOKS.append(void_after_leaving)
    from app.modules.fees.readmission import carry_over
    from app.modules.people import matching

    matching.READMIT_HOOKS["fees"] = carry_over


__all__ = ["carry_forward", "open_dues", "register", "uuid"]
