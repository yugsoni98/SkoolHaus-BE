"""Invoices from approved structures, and daily late fees. Generation is safe to run again:
one invoice per student and instalment."""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.files.sequences import format_number, next_number
from app.modules.academic.models import AcademicYear, SchoolClass
from app.modules.audit.writer import audit
from app.modules.fees import concessions, ledger
from app.modules.fees.ledger import Leg
from app.modules.fees.models import (
    FeeHead,
    FeeInstalment,
    FeeStructure,
    FeeStructureLine,
    Invoice,
    InvoiceLine,
    LateFeeRule,
)
from app.modules.fees.settings import FeesSettings
from app.modules.people.models import Enrolment
from app.modules.platform.models import School


def split(amount: int, shares: list[int], one_time: bool) -> list[int]:
    """Split by percent to the paise; the remainder goes on the first instalment."""
    if one_time:
        return [amount] + [0] * (len(shares) - 1)
    parts = [amount * s // 100 for s in shares]
    parts[0] += amount - sum(parts)
    return parts


def status_of(inv: Invoice) -> str:
    if inv.status == "cancelled":
        return "cancelled"
    if inv.due <= 0:
        return "paid"
    return "part_paid" if inv.paid > 0 else "open"


async def generate(
    db: AsyncSession,
    year: AcademicYear,
    up_to: date,
    dry_run: bool,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
) -> dict[str, Any]:
    school = await db.get(School, year.school_id)
    assert school is not None
    structures = list(
        (
            await db.execute(
                select(FeeStructure).where(
                    FeeStructure.year_id == year.id, FeeStructure.status == "approved"
                )
            )
        ).scalars()
    )
    made, skipped, total = 0, 0, 0
    invoiced: set[uuid.UUID] = set()
    for st in structures:
        insts = list(
            (
                await db.execute(
                    select(FeeInstalment)
                    .where(FeeInstalment.structure_id == st.id)
                    .order_by(FeeInstalment.position)
                )
            ).scalars()
        )
        lines = list(
            (
                await db.execute(
                    select(FeeStructureLine, FeeHead)
                    .join(FeeHead, FeeHead.id == FeeStructureLine.head_id)
                    .where(FeeStructureLine.structure_id == st.id)
                )
            ).all()
        )
        shares = [i.percent for i in insts]
        per_line = {ln.id: split(ln.amount, shares, h.one_time) for ln, h in lines}
        kids = (
            (
                await db.execute(
                    select(Enrolment)
                    .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
                    .where(
                        Enrolment.year_id == year.id,
                        Enrolment.status == "active",
                        SchoolClass.grade_level.in_(st.grade_levels),
                    )
                )
            )
            .scalars()
            .all()
        )
        have = set(
            (
                await db.execute(
                    select(Invoice.student_id, Invoice.instalment_id).where(
                        Invoice.structure_id == st.id
                    )
                )
            ).all()
        )
        for e in kids:
            cons = await concessions.for_student(
                db, e.student_id, year.id, year.school_id, year.org_id, settings.rte_waiver_heads
            )
            for idx, inst in enumerate(insts):
                if inst.due_on > up_to:
                    continue
                if (e.student_id, inst.id) in have:
                    skipped += 1
                    continue
                rows = []
                for ln, h in lines:
                    gross = per_line[ln.id][idx]
                    if gross == 0:
                        continue
                    net, taken = concessions.apply(gross, h.kind, cons, inst.percent)
                    rows.append((h, gross, gross - net, taken))
                gross = sum(r[1] for r in rows)
                off = sum(r[2] for r in rows)
                made += 1
                total += gross - off
                if dry_run:
                    continue
                seq = await next_number(
                    db, year.org_id, year.school_id, "invoice", year.start_date.year
                )
                inv = Invoice(
                    id=uuid7(),
                    org_id=year.org_id,
                    school_id=year.school_id,
                    student_id=e.student_id,
                    year_id=year.id,
                    structure_id=st.id,
                    instalment_id=inst.id,
                    number=format_number(
                        settings.invoice_pattern,
                        short=school.code,
                        year=year.start_date.year,
                        seq=seq,
                    ),
                    label=inst.label,
                    issued_on=date.today(),
                    due_on=inst.due_on,
                    gross=gross,
                    concession=off,
                    late_fee=0,
                    paid=0,
                    created_by=actor_id,
                )
                inv.status = status_of(inv)
                db.add(inv)
                invoiced.add(e.student_id)
                await db.flush()
                legs = [Leg(ledger.RECEIVABLE, debit=gross - off, student_id=e.student_id)]
                for h, g, o, taken in rows:
                    db.add(
                        InvoiceLine(
                            id=uuid7(),
                            org_id=year.org_id,
                            school_id=year.school_id,
                            invoice_id=inv.id,
                            head_id=h.id,
                            head_code=h.code,
                            gross=g,
                            concession=o,
                            concession_codes=[c for c, _ in taken],
                        )
                    )
                    legs.append(Leg(ledger.income(h.code), credit=g))
                    legs.extend(Leg(ledger.concession(c), debit=amt) for c, amt in taken)
                await ledger.post(
                    db,
                    year.org_id,
                    year.school_id,
                    date.today(),
                    f"Invoice {inv.number}",
                    "invoice",
                    inv.id,
                    legs,
                    actor_id,
                )
    if not dry_run and made:
        from app.modules.fees.payments import apply_credit

        for sid in invoiced:
            await apply_credit(db, sid)
        await audit(
            db,
            "fees.invoices.generated",
            target_type="academic_year",
            target_id=year.id,
            changes={"invoices": made, "up_to": str(up_to)},
        )
    return {"dry_run": dry_run, "invoices": made, "already_issued": skipped, "amount": total}


def late_amount(rule: LateFeeRule, due_on: date, today: date) -> int:
    start = due_on + timedelta(days=rule.grace_days)
    if today <= start:
        return 0
    days = (today - start).days
    raw = rule.amount if rule.kind == "flat" else rule.amount * days
    return min(raw, rule.cap)


async def apply_late_fees(db: AsyncSession, school_id: uuid.UUID, today: date) -> int:
    rules = {
        r.structure_id: r
        for r in (
            await db.execute(select(LateFeeRule).where(LateFeeRule.school_id == school_id))
        ).scalars()
    }
    if not rules:
        return 0
    changed = 0
    rows = (
        await db.execute(
            select(Invoice)
            .where(
                Invoice.school_id == school_id,
                Invoice.status.in_(("open", "part_paid")),
                Invoice.due_on < today,
                Invoice.structure_id.in_(rules),
            )
            .with_for_update()
        )
    ).scalars()
    for inv in rows:
        assert inv.structure_id is not None
        target = late_amount(rules[inv.structure_id], inv.due_on, today)
        delta = target - inv.late_fee
        if delta <= 0:
            continue
        inv.late_fee = target
        inv.status = status_of(inv)
        await ledger.post(
            db,
            inv.org_id,
            inv.school_id,
            today,
            f"Late fee {inv.number}",
            "late_fee",
            inv.id,
            [
                Leg(ledger.RECEIVABLE, debit=delta, student_id=inv.student_id),
                Leg(ledger.LATE_FEE, credit=delta),
            ],
        )
        changed += 1
    await db.flush()
    return changed


def invoice_out(inv: Invoice, lines: list[InvoiceLine] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(inv.id),
        "number": inv.number,
        "label": inv.label,
        "student_id": str(inv.student_id),
        "issued_on": inv.issued_on.isoformat(),
        "due_on": inv.due_on.isoformat(),
        "status": inv.status,
        "gross": inv.gross,
        "concession": inv.concession,
        "late_fee": inv.late_fee,
        "paid": inv.paid,
        "due": inv.due,
        "year_id": str(inv.year_id),
        "carried_to_year_id": str(inv.carried_to_year_id) if inv.carried_to_year_id else None,
    }
    if lines is not None:
        out["lines"] = [
            {
                "head": ln.head_code,
                "gross": ln.gross,
                "concession": ln.concession,
                "concessions": ln.concession_codes,
            }
            for ln in lines
        ]
    return out
