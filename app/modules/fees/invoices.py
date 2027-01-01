"""Invoices from approved structures, and daily late fees. Generation is safe to run again:
one invoice per student and instalment."""

import uuid
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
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
from app.modules.people.models import Enrolment, Student
from app.modules.platform.models import School


def split(amount: int, weights: list[int], one_time: bool) -> list[int]:
    """Split by the instalments' weights to the paise, so the parts always add up to the
    amount: 25/25/25/25, 40/30/30, or twelve equal months at 1 each. The few paise left over
    go on the first instalment."""
    if one_time:
        return [amount] + [0] * (len(weights) - 1)
    total = sum(weights) or 1
    parts = [amount * w // total for w in weights]
    parts[0] += amount - sum(parts)
    return parts


def status_of(inv: Invoice) -> str:
    if inv.status == "cancelled":
        return "cancelled"
    if inv.due <= 0:
        return "paid"
    return "part_paid" if inv.paid > 0 else "open"


async def newly_admitted(db: AsyncSession, year: AcademicYear, kids: list[Any]) -> set[uuid.UUID]:
    """Pupils new to the school this year, who pay one-time heads like the admission fee: no
    place here in an earlier year, not brought up from the school's own records
    ("same_school"), and admitted no more than a year before the year starts."""
    ids = [e.student_id for e, _ in kids]
    if not ids:
        return set()
    earlier = set(
        (
            await db.execute(
                select(Enrolment.student_id)
                .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
                .where(
                    Enrolment.student_id.in_(ids),
                    AcademicYear.school_id == year.school_id,
                    AcademicYear.start_date < year.start_date,
                )
            )
        ).scalars()
    )
    since = year.start_date - timedelta(days=366)
    return {
        e.student_id
        for e, admitted_on in kids
        if e.student_id not in earlier
        and e.previous_status != "same_school"
        and admitted_on >= since
    }


def _detail(taken: list[tuple[str, int]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for code, amt in taken:
        out[code] = out.get(code, 0) + amt
    return out


async def _new_invoice(
    db: AsyncSession,
    year: AcademicYear,
    school: School,
    settings: FeesSettings,
    student_id: uuid.UUID,
    *,
    label: str,
    due_on: date,
    rows: list[tuple[FeeHead, int, int, list[tuple[str, int]]]],
    actor_id: uuid.UUID | None,
    structure_id: uuid.UUID | None = None,
    instalment_id: uuid.UUID | None = None,
    note: str | None = None,
) -> Invoice:
    """One invoice with its lines (head, gross, concession, concessions taken) and its
    ledger entry."""
    gross = sum(r[1] for r in rows)
    off = sum(r[2] for r in rows)
    seq = await next_number(db, year.org_id, year.school_id, "invoice", year.start_date.year)
    inv = Invoice(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        student_id=student_id,
        year_id=year.id,
        structure_id=structure_id,
        instalment_id=instalment_id,
        number=format_number(
            settings.invoice_pattern, short=school.code, year=year.start_date.year, seq=seq
        ),
        label=label,
        issued_on=school_today(),
        due_on=due_on,
        gross=gross,
        concession=off,
        late_fee=0,
        paid=0,
        note=note,
        created_by=actor_id,
    )
    inv.status = status_of(inv)
    db.add(inv)
    await db.flush()
    legs = [Leg(ledger.RECEIVABLE, debit=gross - off, student_id=student_id)]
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
                concession_detail=_detail(taken),
            )
        )
        legs.append(Leg(ledger.income(h.code), credit=g))
        legs.extend(Leg(ledger.concession(c), debit=amt) for c, amt in taken)
    await ledger.post(
        db,
        year.org_id,
        year.school_id,
        school_today(),
        f"Invoice {inv.number}",
        "invoice",
        inv.id,
        legs,
        actor_id,
    )
    return inv


def away(e: Enrolment) -> list[tuple[date, date]]:
    """The stretches a pupil who left and came back was away: (last day, day back). A place
    taken up in a later year knows only the day back, so it is away for all before then."""
    spans = []
    for h in e.section_history or []:
        if isinstance(h, dict) and h.get("back"):
            last = date.fromisoformat(str(h["left"])) if h.get("left") else date.min
            spans.append((last, date.fromisoformat(str(h["back"]))))
    return spans


async def _heads_billed(db: AsyncSession, student_id: uuid.UUID) -> set[uuid.UUID]:
    """Fee heads already on a live invoice of the pupil, in any year."""
    rows = await db.execute(
        select(InvoiceLine.head_id)
        .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
        .where(Invoice.student_id == student_id, Invoice.status != "cancelled")
    )
    return {h for h in rows.scalars() if h is not None}


async def generate(
    db: AsyncSession,
    year: AcademicYear,
    up_to: date,
    dry_run: bool,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
    student_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Invoices for every pupil of the year (or one pupil, student_id) for instalments due up
    to `up_to`. A pupil who left and came back isn't billed for instalments due while they
    were away; one voided because they left is billed again if it falls due after that.
    Two runs for the same year at the same moment (Generate pressed twice) take turns on a
    lock, so the second finds the invoices the first made and bills nobody again."""
    if not dry_run:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"fees:generate:{year.id}"},
        )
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
    covered = await _billed_periods(db, year)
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
        weights = [i.weight for i in insts]
        total_weight = sum(weights) or 1
        per_line = {ln.id: split(ln.amount, weights, False) for ln, h in lines}
        kids = list(
            (
                await db.execute(
                    select(Enrolment, Student.admission_date)
                    .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
                    .join(Student, Student.id == Enrolment.student_id)
                    .where(
                        Enrolment.year_id == year.id,
                        Enrolment.status == "active",
                        SchoolClass.grade_level.in_(st.grade_levels),
                        *([Enrolment.student_id == student_id] if student_id else []),
                    )
                )
            ).all()
        )
        new_ones = await newly_admitted(db, year, kids)
        have: set[tuple[uuid.UUID, uuid.UUID | None]] = set()
        voided: dict[tuple[uuid.UUID, uuid.UUID | None], set[str | None]] = {}
        for sid, iid, status, why in (
            await db.execute(
                select(
                    Invoice.student_id, Invoice.instalment_id, Invoice.status, Invoice.void_reason
                ).where(Invoice.structure_id == st.id)
            )
        ).all():
            if status == "cancelled":
                voided.setdefault((sid, iid), set()).add(why)
            else:
                have.add((sid, iid))
        for e, admitted_on in kids:
            cons = await concessions.for_student(
                db, e.student_id, year.id, year.school_id, year.org_id, settings.rte_waiver_heads
            )
            # A pupil who joins mid-year isn't billed for instalments due before they were
            # admitted, and one who comes back isn't billed for the time they were away;
            # one-time heads go on the first instalment they are billed, and a pupil who
            # comes back pays one only if it was never billed to them.
            gone = away(e)
            billable = [
                i
                for i, inst in enumerate(insts)
                if inst.due_on >= admitted_on
                and not any(last < inst.due_on < back for last, back in gone)
            ]
            first = billable[0] if billable else None
            once_billed = await _heads_billed(db, e.student_id) if gone else set()
            for idx in billable:
                inst = insts[idx]
                if inst.due_on > up_to:
                    continue
                reasons = voided.get((e.student_id, inst.id))
                # A void stands, except one made because the pupil left, for an
                # instalment due after they came back.
                void_stands = reasons is not None and not (gone and reasons == {LEFT_SCHOOL})
                if (
                    (e.student_id, inst.id) in have
                    or void_stands
                    or any(
                        sid != st.id and start <= inst.due_on < end
                        for sid, start, end in covered.get(e.student_id, ())
                    )
                ):
                    # already billed, here or, for a pupil who changed class, under the
                    # structure of the class they were in for that period
                    skipped += 1
                    continue
                parts = []
                for ln, h in lines:
                    if h.one_time:
                        new = e.student_id in new_ones and h.id not in once_billed
                        gross = ln.amount if idx == first and new else 0
                    else:
                        gross = per_line[ln.id][idx]
                    if gross:
                        parts.append((h, gross))
                if not parts:  # e.g. an admission-fee instalment for a continuing pupil
                    continue
                results = concessions.apply_lines(
                    [(g, h.kind) for h, g in parts],
                    cons,
                    Fraction(inst.weight, total_weight),
                    settings.concession_mode,
                    settings.concession_order,
                )
                rows = [
                    (h, g, g - net, taken)
                    for (h, g), (net, taken) in zip(parts, results, strict=True)
                ]
                gross = sum(r[1] for r in rows)
                off = sum(r[2] for r in rows)
                made += 1
                total += gross - off
                if dry_run:
                    continue
                inv = await _new_invoice(
                    db,
                    year,
                    school,
                    settings,
                    e.student_id,
                    label=inst.label,
                    due_on=inst.due_on,
                    rows=rows,
                    actor_id=actor_id,
                    structure_id=st.id,
                    instalment_id=inst.id,
                )
                invoiced.add(inv.student_id)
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


async def _billed_periods(
    db: AsyncSession, year: AcademicYear
) -> dict[uuid.UUID, list[tuple[uuid.UUID, date, date]]]:
    """For each pupil, the stretches of the year their structure invoices already cover: an
    instalment runs from its due date to the next instalment's. A pupil who moves to a class
    under another structure isn't billed again for a stretch they have paid for."""
    rows = (
        await db.execute(
            select(Invoice.student_id, Invoice.structure_id, Invoice.instalment_id).where(
                Invoice.year_id == year.id,
                Invoice.structure_id.is_not(None),
                Invoice.instalment_id.is_not(None),
                Invoice.status != "cancelled",
            )
        )
    ).all()
    if not rows:
        return {}
    insts = list(
        (
            await db.execute(
                select(FeeInstalment)
                .where(FeeInstalment.structure_id.in_({r[1] for r in rows}))
                .order_by(FeeInstalment.structure_id, FeeInstalment.due_on)
            )
        ).scalars()
    )
    span: dict[uuid.UUID, tuple[date, date]] = {}
    for a, b in zip(insts, [*insts[1:], None], strict=True):
        end = b.due_on if b is not None and b.structure_id == a.structure_id else date.max
        span[a.id] = (a.due_on, end)
    out: dict[uuid.UUID, list[tuple[uuid.UUID, date, date]]] = {}
    for student_id, structure_id, instalment_id in rows:
        if structure_id is not None and instalment_id in span:
            out.setdefault(student_id, []).append((structure_id, *span[instalment_id]))
    return out


def late_amount(rule: LateFeeRule, due_on: date, today: date) -> int:
    start = due_on + timedelta(days=rule.grace_days)
    if today <= start:
        return 0
    days = (today - start).days
    raw = rule.amount if rule.kind == "flat" else rule.amount * days
    return min(raw, rule.cap)


async def waiting_on_cheques(db: AsyncSession, school_id: uuid.UUID) -> set[uuid.UUID]:
    """Invoices a cheque still clearing will pay, oldest dues first, as it will when it
    clears. Late fee doesn't build up on them meanwhile."""
    from app.modules.fees.models import Payment
    from app.modules.fees.payments import family

    cheques = (
        (
            await db.execute(
                select(Payment).where(
                    Payment.school_id == school_id,
                    Payment.method == "cheque",
                    Payment.status == "pending",
                )
            )
        )
        .scalars()
        .all()
    )
    covered: set[uuid.UUID] = set()
    for chq in cheques:
        students = [chq.student_id]
        if chq.whole_family:
            student = await db.get(Student, chq.student_id)
            if student is not None:
                students = await family(db, student)
        invs = (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.student_id.in_(students),
                    Invoice.school_id == school_id,
                    Invoice.status.in_(("open", "part_paid")),
                )
                .order_by(Invoice.due_on, Invoice.created_at)
            )
        ).scalars()
        left = chq.amount
        for inv in invs:
            if left <= 0:
                break
            if inv.id in covered:  # another cheque already pays it
                continue
            covered.add(inv.id)
            left -= inv.due
    return covered


async def apply_late_fees(db: AsyncSession, school_id: uuid.UUID, today: date) -> int:
    """Late fee as of `today` on overdue invoices, less any waived by hand. None on an
    invoice whose late fee was stopped, or that a cheque still clearing will pay."""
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
        (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.school_id == school_id,
                    Invoice.status.in_(("open", "part_paid")),
                    Invoice.due_on < today,
                    Invoice.structure_id.in_(rules),
                    Invoice.late_fee_stopped.is_(False),
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    clearing = await waiting_on_cheques(db, school_id) if rows else set()
    for inv in rows:
        assert inv.structure_id is not None
        if inv.id in clearing:
            continue
        target = late_amount(rules[inv.structure_id], inv.due_on, today) - inv.late_fee_waived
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


async def waive_late_fee(
    db: AsyncSession,
    inv: Invoice,
    amount: int | None,
    reason: str,
    stop_further: bool,
    actor_id: uuid.UUID | None,
) -> Invoice:
    """Take late fee off an invoice by hand: all of it charged so far unless an amount is
    given, and, with stop_further, none builds up after. Who, how much and why are kept. A
    waiver on an invoice already paid in full gives the difference back as credit."""
    from app.modules.fees.models import LateFeeWaiver
    from app.modules.fees.payments import apply_credit, release

    if inv.status == "cancelled":
        raise Conflict("This invoice is void", code="fees.invoice_void")
    off = inv.late_fee if amount is None else amount
    if off > inv.late_fee:
        raise ValidationFailed(
            "That is more than the late fee on this invoice",
            code="fees.waiver_amount",
            details={"late_fee": inv.late_fee},
        )
    if off == 0 and not stop_further:
        raise ValidationFailed("There is no late fee to waive", code="fees.waiver_amount")
    over = inv.paid - (inv.gross - inv.concession + inv.late_fee - off)
    if over > 0:
        await release(db, inv, over, actor_id)
    inv.late_fee -= off
    inv.late_fee_waived += off
    inv.late_fee_stopped = inv.late_fee_stopped or stop_further
    inv.status = status_of(inv)
    inv.updated_by = actor_id
    if off:
        await ledger.post(
            db,
            inv.org_id,
            inv.school_id,
            school_today(),
            f"Late fee waived on {inv.number}",
            "late_fee",
            inv.id,
            [
                Leg(ledger.LATE_FEE, debit=off),
                Leg(ledger.RECEIVABLE, credit=off, student_id=inv.student_id),
            ],
            actor_id,
        )
    db.add(
        LateFeeWaiver(
            id=uuid7(),
            org_id=inv.org_id,
            school_id=inv.school_id,
            invoice_id=inv.id,
            student_id=inv.student_id,
            amount=off,
            stop_further=stop_further,
            reason=reason,
            created_by=actor_id,
        )
    )
    await db.flush()
    if over > 0:
        await apply_credit(db, inv.student_id)
    await audit(
        db,
        "fees.late_fee.waived",
        target_type="student",
        target_id=inv.student_id,
        school_id=inv.school_id,
        changes={
            "invoice": inv.number,
            "amount": off,
            "stop_further": stop_further,
            "reason": reason,
        },
    )
    return inv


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
        "late_fee_waived": inv.late_fee_waived,
        "late_fee_stopped": inv.late_fee_stopped,
        "paid": inv.paid,
        "due": inv.due,
        "year_id": str(inv.year_id),
        "carried_to_year_id": str(inv.carried_to_year_id) if inv.carried_to_year_id else None,
        "ad_hoc": inv.structure_id is None,
        "note": inv.note,
        "void_reason": inv.void_reason,
        "voided_at": inv.voided_at.isoformat() if inv.voided_at else None,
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


async def ad_hoc(
    db: AsyncSession,
    year: AcademicYear,
    student: Student,
    head: FeeHead,
    amount: int,
    due_on: date,
    reason: str,
    label: str | None,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
) -> Invoice:
    """An invoice raised by hand for one pupil: a late admission fee, a lost library book,
    a trip. No concession is taken off; the reason is kept on the invoice."""
    if year.school_id != student.school_id or head.school_id != student.school_id:
        raise NotFound(code="record.not_found")
    if not head.active:
        raise ValidationFailed("That fee head is switched off", code="fees.head_inactive")
    if not year.start_date <= due_on <= year.end_date + timedelta(days=366):
        raise ValidationFailed(
            "The due date must fall in the year or soon after it", code="fees.due_date"
        )
    school = await db.get(School, year.school_id)
    assert school is not None
    inv = await _new_invoice(
        db,
        year,
        school,
        settings,
        student.id,
        label=label or head.name.get("en", head.code),
        due_on=due_on,
        rows=[(head, amount, 0, [])],
        actor_id=actor_id,
        note=reason,
    )
    from app.modules.fees.payments import apply_credit

    await apply_credit(db, student.id)
    await audit(
        db,
        "fees.invoice.ad_hoc",
        target_type="student",
        target_id=student.id,
        changes={
            "invoice": inv.number,
            "head": head.code,
            "amount": amount,
            "due_on": str(due_on),
            "reason": reason,
        },
    )
    return inv


async def void(
    db: AsyncSession,
    inv: Invoice,
    reason: str,
    move_payments: bool,
    actor_id: uuid.UUID | None,
    audit_each: bool = True,
) -> Invoice:
    """Void an invoice raised in error or no longer owed. It drops out of dues, defaulters and
    the TC check, and its ledger entries are reversed. Money already paid on it must be moved
    to the pupil's credit first (move_payments), where it pays their other dues, or refunded."""
    if inv.status == "cancelled":
        raise Conflict("This invoice is already void", code="fees.invoice_void")
    if inv.paid and not move_payments:
        raise Conflict(
            "Payments are recorded against this invoice. Move them to the pupil's credit, "
            "or refund them, first.",
            code="fees.invoice_paid",
            details={"paid": inv.paid},
        )
    from app.modules.fees.payments import apply_credit, release

    moved = inv.paid
    if moved:
        await release(db, inv, moved, actor_id)
    await ledger.reverse(
        db,
        inv.org_id,
        inv.school_id,
        school_today(),
        f"Void {inv.number}",
        "invoice_void",
        inv.id,
        ("invoice", "late_fee", "concession"),
        actor_id,
    )
    inv.status = "cancelled"
    inv.void_reason = reason
    inv.voided_by = actor_id
    inv.voided_at = datetime.now(UTC)
    inv.updated_by = actor_id
    await db.flush()
    if moved:
        await apply_credit(db, inv.student_id)
    if audit_each:
        await audit(
            db,
            "fees.invoice.voided",
            target_type="student",
            target_id=inv.student_id,
            changes={"invoice": inv.number, "reason": reason, "payments_moved": moved},
        )
    return inv


LEFT_SCHOOL = "left school"


async def void_after_leaving(
    db: AsyncSession, student: Student, on: date, actor_id: uuid.UUID | None
) -> int:
    """When a pupil leaves, invoices due after their last day with nothing paid are voided
    with the reason "left school". Part-paid ones stay for the office to settle."""
    from app.core.modules.guard import module_on

    if not await module_on(db, student.school_id, "fees"):
        return 0
    rows = (
        (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.student_id == student.id,
                    Invoice.status == "open",
                    Invoice.paid == 0,
                    Invoice.due_on > on,
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    for inv in rows:
        await void(db, inv, LEFT_SCHOOL, False, actor_id, audit_each=False)
    if rows:
        await audit(
            db,
            "fees.invoices.voided_on_leaving",
            target_type="student",
            target_id=student.id,
            changes={"invoices": [r.number for r in rows], "left_on": str(on)},
        )
    return len(rows)
