"""/api/v1/me/fees: what a guardian's own children owe, and paying it online."""

import uuid
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.modules.guard import module_on
from app.modules.access.actor import CurrentActor, not_during_support, self_only
from app.modules.fees import invoices, ledger, online, payments
from app.modules.fees.models import Invoice, Payment
from app.modules.fees.settings import FeesSettings
from app.modules.identity.models import Person
from app.modules.people import guardians, students
from app.modules.people.models import Student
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


@router.get("/fees", dependencies=[self_only()])
async def my_fees(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    items = []
    for s, p in await _children(db, actor.account_id):
        invs = (
            await db.execute(
                select(Invoice).where(Invoice.student_id == s.id).order_by(Invoice.due_on)
            )
        ).scalars()
        pays = (
            await db.execute(
                select(Payment)
                .where(Payment.student_id == s.id, Payment.status != "bounced")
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
                "invoices": [invoices.invoice_out(i) for i in invs],
                "payments": [payments.payment_out(x) for x in pays],
            }
        )
    return {"items": items}


@router.get("/fees/payments/{payment_id}/receipt.pdf", dependencies=[self_only()])
async def my_receipt(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    """The receipt of a payment made for one of the guardian's own children."""
    pay = await db.get(Payment, payment_id)
    mine = {s.id for s, _ in await _children(db, actor.account_id)}
    if pay is None or pay.student_id not in mine or pay.status == "bounced":
        raise NotFound(code="record.not_found")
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
