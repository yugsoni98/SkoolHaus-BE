"""/api/v1/me/fees: what a guardian's children owe, and paying it online. A pupil with their
own account sees their own fees and receipts but can't pay or set up AutoPay."""

import uuid
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.modules.guard import module_on
from app.modules.access.actor import CurrentActor, not_during_support, self_only
from app.modules.audit.writer import audit_download
from app.modules.fees import autopay, invoices, ledger, online, payments
from app.modules.fees.models import FeeMandate, GatewayOrder, Invoice, Payment
from app.modules.fees.settings import FeesSettings
from app.modules.identity.models import Person
from app.modules.people import guardians, students
from app.modules.people.models import Student
from app.modules.people.visibility import own_student_ids
from app.modules.platform import settings_store

router = APIRouter()


async def _children(db: TenantDB, account_id: uuid.UUID) -> list[tuple[Student, Person]]:
    rows = (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .where(Student.id.in_(guardians.child_ids_stmt(account_id)))
            .order_by(Person.birth_date)
        )
    ).all()
    out = []
    for s, p in rows:
        if await module_on(db, s.school_id, "fees"):
            out.append((s, p))
    return out


async def _viewable(db: TenantDB, actor: Any) -> list[tuple[Student, Person]]:
    """The guardian's children plus the pupil's own record, with fees on."""
    rows = (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .where(Student.id.in_(own_student_ids(actor)))
            .order_by(Person.birth_date)
        )
    ).all()
    return [(s, p) for s, p in rows if await module_on(db, s.school_id, "fees")]


@router.get("/fees", dependencies=[self_only()])
async def my_fees(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    items = []
    payers = {s.id for s, _ in await _children(db, actor.account_id)}
    for s, p in await _viewable(db, actor):
        invs = (
            await db.execute(
                select(Invoice)
                .where(Invoice.student_id == s.id, Invoice.status != "cancelled")
                .order_by(Invoice.due_on)
            )
        ).scalars()
        pays = (
            await db.execute(
                select(Payment)
                .where(Payment.student_id == s.id, Payment.status.not_in(("bounced", "cancelled")))
                .order_by(Payment.received_on.desc())
                .limit(20)
            )
        ).scalars()
        items.append(
            {
                "student_id": str(s.id),
                "school_id": str(s.school_id),
                "name": students.full_name(p),
                "balance": await ledger.student_balance(db, s.id),
                "can_pay": s.id in payers,
                "invoices": [invoices.invoice_out(i) for i in invs],
                "payments": [payments.payment_out(x) for x in pays],
            }
        )
    return {"items": items}


@router.get("/fees/payments/{payment_id}/receipt.pdf", dependencies=[self_only()])
async def my_receipt(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    """The receipt of a payment made for one of the guardian's own children."""
    pay = await db.get(Payment, payment_id)
    mine = {s.id for s, _ in await _viewable(db, actor)}
    if pay is None or pay.student_id not in mine or pay.status in ("bounced", "cancelled"):
        raise NotFound(code="record.not_found")
    await audit_download(
        db,
        "fees.receipt",
        fmt="pdf",
        target_type="payment",
        target_id=pay.id,
        school_id=pay.school_id,
        receipt_number=pay.receipt_number,
        student_id=pay.student_id,
    )
    return Response(
        await payments.receipt_pdf(db, pay),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{pay.receipt_number.replace("/", "-")}.pdf"'
        },
    )


class MyOrderIn(BaseModel):
    student_id: uuid.UUID
    amount: int | None = Field(default=None, gt=0, le=10**11)
    whole_family: bool = False


@router.post("/fees/orders", status_code=201, dependencies=[self_only()])
async def pay_online(
    body: MyOrderIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    mine = {s.id: s for s, _ in await _children(db, actor.account_id)}
    student = mine.get(body.student_id)
    if student is None:
        raise NotFound(code="record.not_found")
    s: FeesSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, student.school_id, "fees"
    )
    return await online.start_order(
        db, student, body.amount, body.whole_family, s, actor.account_id
    )


async def _settings_for(request: Request, db: TenantDB, org_id: uuid.UUID) -> Any:
    async def read(school_id: uuid.UUID) -> FeesSettings:
        s: FeesSettings = await settings_store.read(
            db, request.app.state.registry, org_id, school_id, "fees"
        )
        return s

    return read


@router.post("/fees/orders/{order_id}/test-pay", dependencies=[self_only()])
async def pay_in_test(
    order_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, str]:
    """Test mode only: finishes checkout as if the parent paid in their UPI app."""
    not_during_support(actor)
    order = await db.get(GatewayOrder, order_id)
    mine = {s.id for s, _ in await _children(db, actor.account_id)}
    if order is None or order.student_id not in mine:
        raise NotFound(code="record.not_found")
    return await online.pay_in_test(db, order, await _settings_for(request, db, actor.org_id))


class MandateIn(BaseModel):
    student_id: uuid.UUID
    max_amount: int = Field(gt=0, le=10**11)
    charge_day: int = Field(ge=1, le=28)
    whole_family: bool = False


async def _my_mandate(db: TenantDB, account_id: uuid.UUID, mandate_id: uuid.UUID) -> FeeMandate:
    m = await db.get(FeeMandate, mandate_id)
    mine = {s.id for s, _ in await _children(db, account_id)}
    if m is None or m.student_id not in mine:
        raise NotFound(code="record.not_found")
    return m


@router.get("/fees/mandates", dependencies=[self_only()])
async def my_mandates(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    mine = [s.id for s, _ in await _children(db, actor.account_id)]
    rows = await db.execute(
        select(FeeMandate)
        .where(FeeMandate.student_id.in_(mine), FeeMandate.status != "cancelled")
        .order_by(FeeMandate.created_at)
    )
    return {"items": [autopay.mandate_out(m) for m in rows.scalars()]}


@router.post("/fees/mandates", status_code=201, dependencies=[self_only()])
async def set_up_autopay(
    body: MandateIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Starts a UPI AutoPay mandate. The parent then approves it in their UPI app."""
    not_during_support(actor)
    mine = {s.id: s for s, _ in await _children(db, actor.account_id)}
    student = mine.get(body.student_id)
    if student is None:
        raise NotFound(code="record.not_found")
    s: FeesSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, student.school_id, "fees"
    )
    m = await autopay.setup(
        db, student, actor.account_id, body.max_amount, body.charge_day, body.whole_family, s
    )
    return autopay.mandate_out(m)


@router.post("/fees/mandates/{mandate_id}/test-approve", dependencies=[self_only()])
async def approve_autopay_in_test(
    mandate_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Test mode only: approves the mandate as the parent's UPI app would."""
    not_during_support(actor)
    m = await _my_mandate(db, actor.account_id, mandate_id)
    return autopay.mandate_out(await autopay.approve_in_test(db, m))


@router.post("/fees/mandates/{mandate_id}/cancel", dependencies=[self_only()])
async def cancel_autopay(
    mandate_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    m = await _my_mandate(db, actor.account_id, mandate_id)
    return autopay.mandate_out(await autopay.cancel(db, m, actor.account_id))
