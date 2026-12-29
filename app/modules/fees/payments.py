"""Payments at the counter and online, allocated to the oldest dues first, across a family's
children when asked. A cheque counts only once it clears; a bounce reopens what it paid."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.core.pdf import rupees, text_pdf
from app.modules.audit.writer import audit
from app.modules.fees import ledger
from app.modules.fees.invoices import status_of
from app.modules.fees.ledger import Leg
from app.modules.fees.models import Invoice, Payment, PaymentAllocation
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


async def _receipt_number(
    db: AsyncSession, student: Student, settings: FeesSettings, on: date
) -> str:
    school = await db.get(School, student.school_id)
    assert school is not None
    seq = await next_number(db, student.org_id, student.school_id, "receipt", on.year)
    return format_number(settings.receipt_pattern, short=school.code, year=on.year, seq=seq)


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
    for inv in invoices:
        if left == 0:
            break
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
    received = on or date.today()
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


async def clear_cheque(
    db: AsyncSession, pay: Payment, whole_family: bool, actor_id: uuid.UUID | None
) -> Payment:
    if pay.method != "cheque" or pay.status != "pending":
        raise Conflict(
            "Only a cheque waiting to clear can be cleared", code="fees.not_pending_cheque"
        )
    pay.status = "cleared"
    student = await db.get(Student, pay.student_id)
    assert student is not None
    await allocate(db, pay, await family(db, student) if whole_family else [student.id], actor_id)
    await _received(db, pay)
    await audit(
        db,
        "fees.cheque.cleared",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number},
    )
    return pay


async def bounce(db: AsyncSession, pay: Payment, actor_id: uuid.UUID | None) -> Payment:
    if pay.method != "cheque" or pay.status not in ("pending", "cleared"):
        raise Conflict("Only a cheque can bounce", code="fees.not_cheque")
    if pay.status == "cleared":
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
            inv = await db.get(Invoice, a.invoice_id)
            assert inv is not None
            inv.paid -= a.amount
            inv.status = status_of(inv)
            back[a.student_id] = back.get(a.student_id, 0) + a.amount
            await db.delete(a)
        if pay.unallocated:
            back[pay.student_id] = back.get(pay.student_id, 0) + pay.unallocated
        await ledger.post(
            db,
            pay.org_id,
            pay.school_id,
            date.today(),
            f"Bounced cheque {pay.receipt_number}",
            "bounce",
            pay.id,
            [Leg(ledger.RECEIVABLE, debit=v, student_id=k) for k, v in back.items()]
            + [Leg(ledger.BANK, credit=pay.amount)],
            actor_id,
        )
    pay.status = "bounced"
    await db.flush()
    await audit(
        db,
        "fees.cheque.bounced",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number},
    )
    return pay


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
        "payer_name": p.payer_name,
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
