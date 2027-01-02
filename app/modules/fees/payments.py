"""Payments at the counter and online, allocated to the oldest dues first, across a family's
children when asked. A cheque counts only once it clears; a bounce reopens what it paid."""

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.core.pdf import rupees, text_pdf
from app.modules.access.actor import maker_checker
from app.modules.audit.writer import audit
from app.modules.fees import ledger
from app.modules.fees.invoices import late_amount, status_of
from app.modules.fees.ledger import Leg
from app.modules.fees.models import (
    Invoice,
    InvoiceLine,
    LateFeeRule,
    Payment,
    PaymentAllocation,
)
from app.modules.fees.settings import FeesSettings
from app.modules.identity.models import Person
from app.modules.people.models import Student, StudentGuardian
from app.modules.people.students import full_name
from app.modules.platform.logo import logo_image
from app.modules.platform.models import School

ACCOUNT = {
    "cash": ledger.CASH,
    "cheque": ledger.BANK,
    "upi": ledger.BANK,
    "card": ledger.BANK,
    "online": ledger.GATEWAY,
}


async def family(db: AsyncSession, student: Student) -> list[uuid.UUID]:
    """The student and every child sharing their primary guardian, in this school first."""
    primary = select(StudentGuardian.guardian_id).where(
        StudentGuardian.student_id == student.id, StudentGuardian.is_primary.is_(True)
    )
    rows = (
        (
            await db.execute(
                select(StudentGuardian.student_id).where(StudentGuardian.guardian_id.in_(primary))
            )
        )
        .scalars()
        .all()
    )
    return list(dict.fromkeys([student.id, *rows]))


def financial_year(on: date) -> tuple[int, str]:
    """India's financial year, April to March: 31 March 2027 is in 2026-27, 1 April 2027
    starts 2027-28. Gives the starting year and the printed form."""
    start = on.year if on.month >= 4 else on.year - 1
    return start, f"{start}-{(start + 1) % 100:02d}"


async def _receipt_number(
    db: AsyncSession, student: Student, settings: FeesSettings, on: date
) -> str:
    """Receipts are numbered afresh each financial year. The sequence kind is new, so the
    numbers kept by calendar year before this change don't run on into it."""
    school = await db.get(School, student.school_id)
    assert school is not None
    start, label = financial_year(on)
    seq = await next_number(db, student.org_id, student.school_id, "receipt_fy", start)
    return format_number(settings.receipt_pattern, short=school.code, year=label, seq=seq)


async def allocate(
    db: AsyncSession, pay: Payment, students: list[uuid.UUID], actor_id: uuid.UUID | None
) -> None:
    invoices = (
        (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.student_id.in_(students),
                    Invoice.school_id == pay.school_id,
                    Invoice.status.in_(("open", "part_paid")),
                )
                .order_by(Invoice.due_on, Invoice.created_at)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    left = pay.amount
    per_student: dict[uuid.UUID, int] = {}
    rules = await _late_rules(db, {i.structure_id for i in invoices if i.late_fee})
    for inv in invoices:
        if left == 0:
            break
        await _late_fee_not_owed(db, inv, rules, pay.received_on, left, actor_id)
        take = min(left, inv.due)
        if take <= 0:
            continue
        inv.paid += take
        inv.status = status_of(inv)
        left -= take
        per_student[inv.student_id] = per_student.get(inv.student_id, 0) + take
        db.add(
            PaymentAllocation(
                id=uuid7(),
                org_id=pay.org_id,
                school_id=pay.school_id,
                payment_id=pay.id,
                invoice_id=inv.id,
                student_id=inv.student_id,
                amount=take,
            )
        )
    pay.unallocated = left
    if left:  # paid ahead: kept as a credit on the paying child's account
        per_student[pay.student_id] = per_student.get(pay.student_id, 0) + left
    legs = [Leg(ACCOUNT[pay.method], debit=pay.amount)]
    legs += [Leg(ledger.RECEIVABLE, credit=v, student_id=k) for k, v in per_student.items()]
    await ledger.post(
        db,
        pay.org_id,
        pay.school_id,
        pay.received_on,
        f"Receipt {pay.receipt_number}",
        "payment",
        pay.id,
        legs,
        actor_id,
    )
    await db.flush()


async def _late_rules(
    db: AsyncSession, structure_ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, LateFeeRule]:
    ids = [i for i in structure_ids if i is not None]
    if not ids:
        return {}
    rows = (
        await db.execute(select(LateFeeRule).where(LateFeeRule.structure_id.in_(ids)))
    ).scalars()
    return {r.structure_id: r for r in rows}


async def _late_fee_not_owed(
    db: AsyncSession,
    inv: Invoice,
    rules: dict[uuid.UUID, LateFeeRule],
    received_on: date,
    left: int,
    actor_id: uuid.UUID | None,
) -> None:
    """A receipt dated earlier than today, or a cheque handed in before it cleared, that
    settles an invoice shows the late fee charged after that day was never owed: it comes
    off, with a ledger entry, before the money is put against the invoice."""
    rule = rules.get(inv.structure_id) if inv.structure_id else None
    if rule is None or not inv.late_fee:
        return
    owed = max(0, late_amount(rule, inv.due_on, received_on) - inv.late_fee_waived)
    extra = inv.late_fee - owed
    if extra <= 0 or left < inv.due - extra:
        return
    inv.late_fee = owed
    inv.status = status_of(inv)
    await ledger.post(
        db,
        inv.org_id,
        inv.school_id,
        school_today(),
        f"Late fee on {inv.number} not owed: paid on {received_on.strftime('%d/%m/%Y')}",
        "late_fee",
        inv.id,
        [
            Leg(ledger.LATE_FEE, debit=extra),
            Leg(ledger.RECEIVABLE, credit=extra, student_id=inv.student_id),
        ],
        actor_id,
    )


async def _received(db: AsyncSession, pay: Payment) -> None:
    """For the receipt message. Ids and small facts only."""
    await emit(
        db,
        "fees.payment.received",
        {
            "payment_id": str(pay.id),
            "student_id": str(pay.student_id),
            "amount": pay.amount,
            "receipt": pay.receipt_number,
        },
    )


# Payments whose reference still stands. A bounced cheque can be handed in again, and a
# cancelled receipt was a mistake, so neither blocks the same reference.
_LIVE = ("pending", "cleared", "refunded")


async def _refuse_repeated_reference(
    db: AsyncSession, student: Student, method: str, reference: str
) -> None:
    """The same UPI or card transaction, or the same pupil's cheque, is money received once.
    A second receipt for it (a double press of Save on a slow connection, or two cashiers
    entering one slip) is refused with the receipt that already has it. Two requests at the
    same moment wait for each other on a lock for that reference, so only one gets through."""
    ref = reference.strip()
    key = f"fees:pay:{student.school_id}:{method}:{ref.upper()}"
    if method == "cheque":
        key += f":{student.id}"
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})
    stmt = select(Payment).where(
        Payment.school_id == student.school_id,
        Payment.method == method,
        Payment.reference.is_not(None),
        func.upper(func.trim(Payment.reference)) == ref.upper(),
        Payment.status.in_(_LIVE),
    )
    if method == "cheque":
        stmt = stmt.where(Payment.student_id == student.id)
    same = (await db.execute(stmt.limit(1))).scalar_one_or_none()
    if same is not None:
        raise Conflict(
            f"This {'cheque' if method == 'cheque' else 'transaction'} is already on receipt "
            f"{same.receipt_number}",
            code="fees.duplicate_reference",
            details={"payment_id": str(same.id), "receipt_number": same.receipt_number},
        )


async def collect(
    db: AsyncSession,
    student: Student,
    amount: int,
    method: str,
    reference: str | None,
    payer: str | None,
    on: date | None,
    whole_family: bool,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
    provider_payment_id: str | None = None,
    gateway_order_id: uuid.UUID | None = None,
) -> Payment:
    if amount <= 0:
        raise ValidationFailed("The amount must be more than zero", code="fees.amount")
    if method in ("cheque", "upi", "card") and not reference:
        raise ValidationFailed(
            "Give the cheque number or transaction reference", code="fees.reference"
        )
    received = on or school_today()
    if provider_payment_id is None and reference and method in ("upi", "card", "cheque"):
        await _refuse_repeated_reference(db, student, method, reference)
    pay = Payment(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        receipt_number=await _receipt_number(db, student, settings, received),
        student_id=student.id,
        payer_name=payer,
        method=method,
        amount=amount,
        received_on=received,
        reference=reference,
        status="pending" if method == "cheque" else "cleared",
        whole_family=whole_family,
        cleared_on=None if method == "cheque" else received,
        provider_payment_id=provider_payment_id,
        gateway_order_id=gateway_order_id,
        created_by=actor_id,
    )
    db.add(pay)
    await db.flush()
    if pay.status == "cleared":
        await allocate(
            db, pay, await family(db, student) if whole_family else [student.id], actor_id
        )
        await _received(db, pay)
    await audit(
        db,
        "fees.payment.received",
        target_type="student",
        target_id=student.id,
        changes={"receipt": pay.receipt_number, "amount": amount, "method": method},
    )
    return pay


async def _lock(db: AsyncSession, pay: Payment) -> None:
    """Hold the receipt's row until the change commits, reading it again first, so two
    requests at the same moment (a cheque cleared twice, a cancel approved twice) take turns
    and the second sees what the first did."""
    await db.refresh(pay, with_for_update=True)


async def clear_cheque(
    db: AsyncSession, pay: Payment, whole_family: bool, actor_id: uuid.UUID | None
) -> Payment:
    """A cheque that clears pays the dues as on the day it was handed in. One taken for the
    whole family settles every child's dues, as it was taken."""
    await _lock(db, pay)
    if pay.method != "cheque" or pay.status != "pending":
        raise Conflict(
            "Only a cheque waiting to clear can be cleared", code="fees.not_pending_cheque"
        )
    pay.status = "cleared"
    pay.cleared_on = school_today()
    pay.whole_family = pay.whole_family or whole_family
    student = await db.get(Student, pay.student_id)
    assert student is not None
    await allocate(
        db, pay, await family(db, student) if pay.whole_family else [student.id], actor_id
    )
    await _received(db, pay)
    await audit(
        db,
        "fees.cheque.cleared",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number},
    )
    return pay


async def bounce(
    db: AsyncSession,
    pay: Payment,
    actor_id: uuid.UUID | None,
    settings: FeesSettings | None = None,
) -> Payment:
    """A cheque that bounces reopens what it paid. Money already refunded on it went out for
    a payment that never came in, so it is billed back to the family on an invoice of its
    own, and the journal still balances."""
    await _lock(db, pay)
    if pay.method != "cheque" or pay.status not in ("pending", "cleared", "refunded"):
        raise Conflict("Only a cheque can bounce", code="fees.not_cheque")
    if pay.status in ("cleared", "refunded"):
        allocs = (
            (
                await db.execute(
                    select(PaymentAllocation).where(PaymentAllocation.payment_id == pay.id)
                )
            )
            .scalars()
            .all()
        )
        back: dict[uuid.UUID, int] = {}
        for a in allocs:
            inv = await db.get(Invoice, a.invoice_id, with_for_update=True)
            assert inv is not None
            inv.paid -= a.amount
            inv.status = status_of(inv)
            back[a.student_id] = back.get(a.student_id, 0) + a.amount
            await db.delete(a)
        if pay.unallocated:
            back[pay.student_id] = back.get(pay.student_id, 0) + pay.unallocated
        refunded = pay.amount - sum(back.values())
        await ledger.post(
            db,
            pay.org_id,
            pay.school_id,
            school_today(),
            f"Bounced cheque {pay.receipt_number}",
            "bounce",
            pay.id,
            [Leg(ledger.RECEIVABLE, debit=v, student_id=k) for k, v in back.items()]
            + [Leg(ledger.BOUNCED_REFUNDS, debit=refunded)]
            + [Leg(ledger.BANK, credit=pay.amount)],
            actor_id,
        )
        if refunded > 0:
            await _bill_back_refund(db, pay, refunded, settings or FeesSettings(), actor_id)
    pay.status = "bounced"
    pay.unallocated = 0
    pay.bounced_on = school_today()
    await db.flush()
    await audit(
        db,
        "fees.cheque.bounced",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number},
    )
    return pay


async def _bill_back_refund(
    db: AsyncSession,
    pay: Payment,
    amount: int,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
) -> Invoice:
    """An invoice for money refunded on a cheque that then bounced, due at once."""
    from app.modules.academic.models import AcademicYear

    today = school_today()
    years = list(
        (
            await db.execute(
                select(AcademicYear)
                .where(AcademicYear.school_id == pay.school_id)
                .order_by(AcademicYear.start_date.desc())
            )
        ).scalars()
    )
    year = next((y for y in years if y.start_date <= today <= y.end_date), None) or years[0]
    school = await db.get(School, pay.school_id)
    assert school is not None
    seq = await next_number(db, pay.org_id, pay.school_id, "invoice", year.start_date.year)
    inv = Invoice(
        id=uuid7(),
        org_id=pay.org_id,
        school_id=pay.school_id,
        student_id=pay.student_id,
        year_id=year.id,
        number=format_number(
            settings.invoice_pattern, short=school.code, year=year.start_date.year, seq=seq
        ),
        label="Refund on a bounced cheque",
        issued_on=today,
        due_on=today,
        gross=amount,
        concession=0,
        late_fee=0,
        paid=0,
        note=f"Refunded on cheque receipt {pay.receipt_number}, which bounced",
        created_by=actor_id,
    )
    inv.status = status_of(inv)
    db.add(inv)
    await db.flush()
    db.add(
        InvoiceLine(
            id=uuid7(),
            org_id=pay.org_id,
            school_id=pay.school_id,
            invoice_id=inv.id,
            head_code="REFUND",
            gross=amount,
        )
    )
    await ledger.post(
        db,
        pay.org_id,
        pay.school_id,
        today,
        f"Invoice {inv.number}",
        "invoice",
        inv.id,
        [
            Leg(ledger.RECEIVABLE, debit=amount, student_id=pay.student_id),
            Leg(ledger.BOUNCED_REFUNDS, credit=amount),
        ],
        actor_id,
    )
    return inv


async def get(db: AsyncSession, payment_id: uuid.UUID) -> Payment:
    row = await db.get(Payment, payment_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def receipt_pdf(db: AsyncSession, pay: Payment) -> bytes:
    school = await db.get(School, pay.school_id)
    student = await db.get(Student, pay.student_id)
    assert school is not None
    assert student is not None
    person = await db.get(Person, student.person_id)
    assert person is not None
    allocs = (
        await db.execute(
            select(PaymentAllocation, Invoice)
            .join(Invoice, Invoice.id == PaymentAllocation.invoice_id)
            .where(PaymentAllocation.payment_id == pay.id)
        )
    ).all()
    lines: list[tuple[str, int, bool]] = [
        (school.name.get("en", school.code), 16, True),
        ("Fee receipt", 13, True),
        (
            f"Receipt no. {pay.receipt_number}    Date {pay.received_on.strftime('%d/%m/%Y')}",
            11,
            False,
        ),
        (f"Student: {full_name(person)}    Admission no. {student.admission_number}", 11, False),
        (f"Received from: {pay.payer_name or '-'}", 11, False),
        (
            f"Mode: {pay.method.upper()}{'  Ref ' + pay.reference if pay.reference else ''}",
            11,
            False,
        ),
        ("", 8, False),
    ]
    for a, inv in allocs:
        lines.append((f"{inv.number}  {inv.label}:  Rs {rupees(a.amount)}", 11, False))
    if pay.unallocated:
        lines.append((f"Paid ahead (credit):  Rs {rupees(pay.unallocated)}", 11, False))
    lines += [("", 8, False), (f"Total received:  Rs {rupees(pay.amount)}", 13, True)]
    if pay.status == "pending":
        lines.append(("Subject to the cheque clearing.", 10, False))
    if pay.status == "bounced":
        lines.append(("CHEQUE BOUNCED - this receipt is void.", 12, True))
    if pay.status == "cancelled":
        lines.append(("CANCELLED - this receipt is void.", 12, True))
        lines.append((f"Reason: {pay.cancel_reason or '-'}", 10, False))
    lines.append(("Computer-generated receipt.", 9, False))
    return text_pdf(lines, title=f"Receipt {pay.receipt_number}", logo=await logo_image(db, school))


def payment_out(p: Payment) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "receipt_number": p.receipt_number,
        "student_id": str(p.student_id),
        "method": p.method,
        "amount": p.amount,
        "received_on": p.received_on.isoformat(),
        "reference": p.reference,
        "status": p.status,
        "unallocated": p.unallocated,
        "refunded": p.refunded,
        "whole_family": p.whole_family,
        "cleared_on": p.cleared_on.isoformat() if p.cleared_on else None,
        "bounced_on": p.bounced_on.isoformat() if p.bounced_on else None,
        "payer_name": p.payer_name,
        "cancel_reason": p.cancel_reason,
        "cancel_pending": p.cancel_requested_by is not None and p.status != "cancelled",
        "cancelled_at": p.cancelled_at.isoformat() if p.cancelled_at else None,
    }


async def apply_credit(db: AsyncSession, student_id: uuid.UUID) -> int:
    """Use money paid ahead on new dues. The ledger already holds it against the student's
    receivable, so this only links the payment to the invoice."""
    pays = (
        (
            await db.execute(
                select(Payment)
                .where(
                    Payment.student_id == student_id,
                    Payment.status == "cleared",
                    Payment.unallocated > 0,
                )
                .order_by(Payment.received_on, Payment.created_at)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if not pays:
        return 0
    invs = (
        (
            await db.execute(
                select(Invoice)
                .where(Invoice.student_id == student_id, Invoice.status.in_(("open", "part_paid")))
                .order_by(Invoice.due_on, Invoice.created_at)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    used = 0
    for pay in pays:
        for inv in invs:
            if pay.unallocated == 0:
                break
            take = min(pay.unallocated, inv.due)
            if take <= 0:
                continue
            inv.paid += take
            inv.status = status_of(inv)
            pay.unallocated -= take
            used += take
            db.add(
                PaymentAllocation(
                    id=uuid7(),
                    org_id=pay.org_id,
                    school_id=pay.school_id,
                    payment_id=pay.id,
                    invoice_id=inv.id,
                    student_id=student_id,
                    amount=take,
                )
            )
    await db.flush()
    return used


async def release(db: AsyncSession, inv: Invoice, amount: int, actor_id: uuid.UUID | None) -> None:
    """Take `amount` of what was paid on an invoice off it, newest payment first, and keep it
    as credit on the payment it came from. Where that payment was made by a sibling's receipt,
    the credit moves back to that sibling's account, where the payment sits."""
    allocs = (
        (
            await db.execute(
                select(PaymentAllocation)
                .where(PaymentAllocation.invoice_id == inv.id)
                .order_by(PaymentAllocation.created_at.desc(), PaymentAllocation.id.desc())
            )
        )
        .scalars()
        .all()
    )
    left = min(amount, inv.paid)
    for a in allocs:
        if left == 0:
            break
        take = min(left, a.amount)
        pay = await db.get(Payment, a.payment_id, with_for_update=True)
        assert pay is not None
        pay.unallocated += take
        a.amount -= take
        if a.amount == 0:
            await db.delete(a)
        inv.paid -= take
        left -= take
        if pay.student_id != inv.student_id:
            await ledger.post(
                db,
                inv.org_id,
                inv.school_id,
                school_today(),
                f"Credit from {inv.number} back to receipt {pay.receipt_number}",
                "credit_move",
                pay.id,
                [
                    Leg(ledger.RECEIVABLE, debit=take, student_id=inv.student_id),
                    Leg(ledger.RECEIVABLE, credit=take, student_id=pay.student_id),
                ],
                actor_id,
            )
    inv.status = status_of(inv)
    await db.flush()


def _can_cancel(pay: Payment) -> None:
    if pay.status not in ("pending", "cleared"):
        raise Conflict(
            "Only a receipt still standing can be cancelled", code="fees.receipt_not_cancellable"
        )
    if pay.method == "online":
        raise Conflict(
            "An online payment reached the school's account; refund it instead",
            code="fees.receipt_online",
        )
    if pay.refunded:
        raise Conflict(
            "Part of this receipt was refunded, so it can't be cancelled",
            code="fees.receipt_refunded",
        )


async def _do_cancel(db: AsyncSession, pay: Payment, actor_id: uuid.UUID | None) -> Payment:
    """Undo a receipt entered by mistake: what it paid is due again and its ledger entries are
    reversed. No money goes out, so nothing is booked as a refund; the number stays used."""
    allocs = (
        (await db.execute(select(PaymentAllocation).where(PaymentAllocation.payment_id == pay.id)))
        .scalars()
        .all()
    )
    touched: set[uuid.UUID] = set()
    for a in allocs:
        inv = await db.get(Invoice, a.invoice_id, with_for_update=True)
        assert inv is not None
        inv.paid -= a.amount
        inv.status = status_of(inv)
        touched.add(inv.id)
        await db.delete(a)
    await ledger.reverse(
        db,
        pay.org_id,
        pay.school_id,
        school_today(),
        f"Cancelled receipt {pay.receipt_number}",
        "receipt_cancel",
        pay.id,
        ("payment", "credit_move"),
        actor_id,
    )
    pay.status = "cancelled"
    pay.unallocated = 0
    pay.cancelled_by = actor_id
    pay.cancelled_at = datetime.now(UTC)
    pay.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "fees.receipt.cancelled",
        target_type="student",
        target_id=pay.student_id,
        changes={
            "receipt": pay.receipt_number,
            "amount": pay.amount,
            "reason": pay.cancel_reason,
            "asked_by": str(pay.cancel_requested_by) if pay.cancel_requested_by else None,
            "invoices_reopened": len(touched),
        },
    )
    return pay


async def cancel(
    db: AsyncSession,
    pay: Payment,
    reason: str,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
) -> Payment:
    """Cancel a receipt, or, where the school's settings ask for two people, ask for it to be
    cancelled; someone else then approves."""
    await _lock(db, pay)
    _can_cancel(pay)
    if pay.cancel_requested_by is not None:
        raise Conflict(
            "Cancelling this receipt is already asked for", code="fees.receipt_cancel_pending"
        )
    pay.cancel_reason = reason
    pay.cancel_requested_by = actor_id
    pay.cancel_requested_at = datetime.now(UTC)
    if not settings.receipt_cancel_needs_two_people:
        return await _do_cancel(db, pay, actor_id)
    await db.flush()
    await audit(
        db,
        "fees.receipt.cancel_requested",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number, "amount": pay.amount, "reason": reason},
    )
    return pay


async def decide_cancel(
    db: AsyncSession, pay: Payment, approve: bool, note: str | None, actor_id: uuid.UUID
) -> Payment:
    await _lock(db, pay)
    if pay.cancel_requested_by is None or pay.status == "cancelled":
        raise Conflict(
            "Nobody has asked to cancel this receipt", code="fees.receipt_cancel_not_asked"
        )
    maker_checker(pay.cancel_requested_by, actor_id)
    if approve:
        _can_cancel(pay)
        return await _do_cancel(db, pay, actor_id)
    asked_reason = pay.cancel_reason
    pay.cancel_reason = pay.cancel_requested_by = pay.cancel_requested_at = None
    await db.flush()
    await audit(
        db,
        "fees.receipt.cancel_rejected",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number, "reason": asked_reason, "note": note},
    )
    return pay
