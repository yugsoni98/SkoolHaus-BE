"""/api/v1/fees: heads, structures, concessions, invoices, payments and reports."""

import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select

from app.core.clock import school_date, school_today
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound, ValidationFailed
from app.core.http.idempotency import Idempotency
from app.core.http.pagination import page_from_rows, paginate
from app.core.jobs import service as jobs
from app.core.text import CleanOrNone
from app.modules.academic.models import AcademicYear
from app.modules.access import job_actor
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.audit.writer import audit, audit_download
from app.modules.fees import (
    autopay,
    bank,
    concessions,
    invoices,
    ledger,
    online,
    payments,
    reconcile,
    structures,
    yearend,
)
from app.modules.fees import background as fee_jobs
from app.modules.fees.models import (
    Concession,
    FeeHead,
    FeeMandate,
    FeeRefund,
    FeeStructure,
    GatewayAccount,
    Invoice,
    InvoiceLine,
    LateFeeWaiver,
    Payment,
    ReconIssue,
    StudentConcession,
)
from app.modules.fees.schemas import (
    ApproveIn,
    ConcessionIn,
    DecideIn,
    HeadIn,
    HeadPatch,
    StructureIn,
    StudentConcessionIn,
)
from app.modules.fees.settings import FeesSettings
from app.modules.people import visibility
from app.modules.people.models import Student
from app.modules.platform import settings_store

router = APIRouter()

S_R, S_W, S_A = "fees.structure.read", "fees.structure.manage", "fees.structure.approve"
IST = ZoneInfo("Asia/Kolkata")
I_R, I_G = "fees.invoice.read", "fees.invoice.generate"
P_C, P_R = "fees.payment.collect", "fees.payment.refund"
C_Q, C_A = "fees.concession.request", "fees.concession.approve"


async def fees_settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> FeesSettings:
    s: FeesSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "fees"
    )
    return s


async def _page(
    db: TenantDB, stmt: Select[Any], id_column: Any, cursor: str | None, limit: int
) -> tuple[list[Any], str | None]:
    rows = list((await db.execute(paginate(stmt, id_column, cursor, limit))).scalars())
    return page_from_rows(rows, limit, lambda r: r.id)


def _school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")


async def _structure(db: TenantDB, actor: Actor, sid: uuid.UUID, code: str) -> FeeStructure:
    row = await structures.get(db, sid)
    _school(actor, code, row.school_id)
    return row


# Heads and structures -----------------------------------------------------------------


@router.get("/heads", dependencies=[require(S_R)])
async def list_heads(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    _school(actor, S_R, school_id)
    rows = (
        await db.execute(
            select(FeeHead).where(FeeHead.school_id == school_id).order_by(FeeHead.code)
        )
    ).scalars()
    return {"items": [structures.head_out(h) for h in rows]}


@router.post("/heads", status_code=201, dependencies=[require(S_W)])
async def add_head(body: HeadIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    _school(actor, S_W, body.school_id)
    return structures.head_out(await structures.add_head(db, actor.org_id, body, actor.account_id))


@router.patch("/heads/{head_id}", dependencies=[require(S_W)])
async def change_head(
    head_id: uuid.UUID, body: HeadPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    h = await db.get(FeeHead, head_id)
    if h is None:
        raise NotFound(code="record.not_found")
    _school(actor, S_W, h.school_id)
    was = {"name": h.name, "active": h.active}
    if body.name is not None:
        h.name = body.name
    if body.active is not None:
        h.active = body.active
    await db.flush()
    now = {"name": h.name, "active": h.active}
    await audit(
        db,
        "fees.head.changed",
        target_type="fee_head",
        target_id=h.id,
        school_id=h.school_id,
        changes={k: {"from": was[k], "to": now[k]} for k in was if was[k] != now[k]},
    )
    return structures.head_out(h)


@router.get("/structures", dependencies=[require(S_R)])
async def list_structures(
    year_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, S_R, year.school_id)
    rows = (
        await db.execute(
            select(FeeStructure).where(FeeStructure.year_id == year_id).order_by(FeeStructure.name)
        )
    ).scalars()
    return {"items": [await structures.parts(db, r) for r in rows]}


@router.post("/structures", status_code=201, dependencies=[require(S_W)])
async def add_structure(body: StructureIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    year = await db.get(AcademicYear, body.year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, S_W, year.school_id)
    return await structures.parts(db, await structures.create(db, body, actor.account_id))


@router.put("/structures/{structure_id}", dependencies=[require(S_W)])
async def replace_structure(
    structure_id: uuid.UUID, body: StructureIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _structure(db, actor, structure_id, S_W)
    return await structures.parts(db, await structures.replace(db, row, body))


@router.post("/structures/{structure_id}/approve", dependencies=[require(S_A)])
async def approve_structure(
    structure_id: uuid.UUID, body: ApproveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _structure(db, actor, structure_id, S_A)
    row = await structures.approve(
        db, row, body.approval_reference, body.approved_on, actor.account_id
    )
    return await structures.parts(db, row)


# Concessions --------------------------------------------------------------------------


@router.get("/concessions", dependencies=[require(S_R)])
async def list_concessions(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    _school(actor, S_R, school_id)
    rows = (
        await db.execute(
            select(Concession).where(Concession.school_id == school_id).order_by(Concession.code)
        )
    ).scalars()
    return {
        "items": [
            {
                "id": str(c.id),
                "code": c.code,
                "name": c.name,
                "kind": c.kind,
                "value": c.value,
                "head_kinds": c.head_kinds,
                "needs_approval": c.needs_approval,
            }
            for c in rows
        ]
    }


@router.post("/concessions", status_code=201, dependencies=[require(S_W)])
async def add_concession(body: ConcessionIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    _school(actor, S_W, body.school_id)
    c = await concessions.add(db, actor.org_id, body, actor.account_id)
    return {"id": str(c.id), "code": c.code}


@router.post("/student-concessions", status_code=201, dependencies=[require(C_Q)])
async def ask_concession(
    body: StudentConcessionIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await db.get(Student, body.student_id)
    if student is None:
        raise NotFound(code="record.not_found")
    _school(actor, C_Q, student.school_id)
    s = await fees_settings(request, db, actor, student.school_id)
    return concessions.out(await concessions.request(db, body, actor.account_id, s))


@router.get("/student-concessions", dependencies=[require(I_R)])
async def list_student_concessions(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB, status: str | None = None
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    stmt = select(StudentConcession).where(StudentConcession.school_id == school_id)
    if status:
        stmt = stmt.where(StudentConcession.status == status)
    return {"items": [concessions.out(r) for r in (await db.execute(stmt)).scalars()]}


@router.post("/student-concessions/{row_id}/decide", dependencies=[require(C_A)])
async def decide_concession(
    row_id: uuid.UUID, body: DecideIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await db.get(StudentConcession, row_id)
    if row is None:
        raise NotFound(code="record.not_found")
    _school(actor, C_A, row.school_id)
    s = await fees_settings(request, db, actor, row.school_id)
    return concessions.out(
        await concessions.decide(
            db, row, body.approve, body.note, actor.account_id, s.concession_needs_two_people, s
        )
    )


# Invoices -----------------------------------------------------------------------------


@router.post("/invoices/generate", dependencies=[require(I_G)])
async def generate(
    year_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    up_to: date | None = None,
    dry_run: bool = True,
    background: bool = False,
) -> dict[str, Any]:
    """With background=true the run is queued (202) and followed at GET /jobs/{id}."""
    not_during_support(actor)
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, I_G, year.school_id)
    s = await fees_settings(request, db, actor, year.school_id)
    until = up_to or school_today() + timedelta(days=30)
    if background:
        job = await jobs.enqueue(
            db,
            fee_jobs.GENERATE,
            {
                "year_id": str(year.id),
                "up_to": until.isoformat(),
                "dry_run": dry_run,
                "settings": s.model_dump(mode="json"),
            },
            org_id=actor.org_id,
            account_id=actor.account_id,
            school_id=year.school_id,
        )
        response.status_code = 202
        return jobs.accepted(job)
    return await invoices.generate(db, year, until, dry_run, s, actor.account_id)


@router.get("/invoices", dependencies=[require(I_R)])
async def list_invoices(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    status: str | None = None,
    overdue: bool = False,
    student_id: uuid.UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, object]:
    """One page of a school's invoices, oldest first. Follow next_cursor for the rest."""
    _school(actor, I_R, school_id)
    stmt = select(Invoice).where(Invoice.school_id == school_id)
    if status:
        stmt = stmt.where(Invoice.status == status)
    if overdue:
        stmt = stmt.where(
            Invoice.status.in_(("open", "part_paid")), Invoice.due_on < school_today()
        )
    if student_id:
        stmt = stmt.where(Invoice.student_id == student_id)
    rows, nxt = await _page(db, stmt, Invoice.id, cursor, limit)
    return {"items": [invoices.invoice_out(i) for i in rows], "next_cursor": nxt}


@router.get("/student-totals", dependencies=[require(I_R)])
async def student_totals(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    """Billed, paid and due for every student of the school, added up in the database, so a
    school of any size gets its totals in one call."""
    _school(actor, I_R, school_id)
    billed = Invoice.gross - Invoice.concession + Invoice.late_fee
    rows = await db.execute(
        select(
            Invoice.student_id,
            func.sum(billed),
            func.sum(Invoice.paid),
            func.sum(billed - Invoice.paid),
        )
        .where(Invoice.school_id == school_id, Invoice.status != "cancelled")
        .group_by(Invoice.student_id)
    )
    return {
        "items": [
            {"student_id": str(sid), "billed": int(b or 0), "paid": int(p or 0), "due": int(d or 0)}
            for sid, b, p, d in rows.all()
        ]
    }


@router.get("/due-by-month", dependencies=[require(I_R)])
async def due_by_month(
    school_id: uuid.UUID, start: date, end: date, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    """What was billed for each month between two dates, by due date, for the dashboard."""
    _school(actor, I_R, school_id)
    if end < start or (end - start).days > 800:
        raise ValidationFailed("Pick up to about two years, start first", code="fees.range")
    month = func.date_trunc("month", Invoice.due_on)
    rows = await db.execute(
        select(month, func.sum(Invoice.gross - Invoice.concession))
        .where(
            Invoice.school_id == school_id,
            Invoice.status != "cancelled",
            Invoice.due_on >= start,
            Invoice.due_on <= end,
        )
        .group_by(month)
        .order_by(month)
    )
    return {
        "items": [{"month": m.date().isoformat()[:7], "billed": int(v or 0)} for m, v in rows.all()]
    }


@router.get("/students/{student_id}/account", dependencies=[require(I_R)])
async def student_account(
    student_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    student = await visibility.get_visible(db, actor, I_R, student_id)
    invs = (
        (
            await db.execute(
                select(Invoice).where(Invoice.student_id == student.id).order_by(Invoice.due_on)
            )
        )
        .scalars()
        .all()
    )
    lines = {i.id: [] for i in invs}  # type: dict[uuid.UUID, list[InvoiceLine]]
    for ln in (
        await db.execute(select(InvoiceLine).where(InvoiceLine.invoice_id.in_(list(lines))))
    ).scalars():
        lines[ln.invoice_id].append(ln)
    pays = (
        await db.execute(
            select(Payment).where(Payment.student_id == student.id).order_by(Payment.received_on)
        )
    ).scalars()
    return {
        "student_id": str(student.id),
        "balance": await ledger.student_balance(db, student.id),
        "invoices": [invoices.invoice_out(i, lines[i.id]) for i in invs],
        "payments": [payments.payment_out(p) for p in pays],
    }


class AdHocIn(BaseModel):
    student_id: uuid.UUID
    year_id: uuid.UUID
    head_id: uuid.UUID
    amount: int = Field(gt=0, le=10**11)
    due_on: date
    reason: str = Field(min_length=3, max_length=300)
    label: str | None = Field(default=None, min_length=1, max_length=80)


class VoidIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)
    move_payments: bool = False


@router.post("/invoices/ad-hoc", status_code=201, dependencies=[require(I_G)])
async def ad_hoc_invoice(
    body: AdHocIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """One invoice for one pupil, raised by hand, with the reason."""
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, I_G, body.student_id)
    year = await db.get(AcademicYear, body.year_id)
    head = await db.get(FeeHead, body.head_id)
    if year is None or head is None:
        raise NotFound(code="record.not_found")
    s = await fees_settings(request, db, actor, student.school_id)
    inv = await invoices.ad_hoc(
        db,
        year,
        student,
        head,
        body.amount,
        body.due_on,
        body.reason,
        body.label,
        s,
        actor.account_id,
    )
    return invoices.invoice_out(inv)


@router.post("/invoices/{invoice_id}/void", dependencies=[require(I_G)])
async def void_invoice(
    invoice_id: uuid.UUID, body: VoidIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Void an invoice; with move_payments, what was paid on it becomes the pupil's credit."""
    not_during_support(actor)
    inv = await db.get(Invoice, invoice_id, with_for_update=True)
    if inv is None:
        raise NotFound(code="record.not_found")
    await visibility.get_visible(db, actor, I_G, inv.student_id)
    inv = await invoices.void(db, inv, body.reason, body.move_payments, actor.account_id)
    return invoices.invoice_out(inv)


@router.post("/late-fees/run", dependencies=[require(I_G)])
async def run_late_fees(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB, on: date | None = None
) -> dict[str, Any]:
    not_during_support(actor)
    _school(actor, I_G, school_id)
    day = on or school_today()
    if day > school_today():
        raise ValidationFailed(
            "Late fees can't be worked out for a day still to come", code="fees.future_date"
        )
    n = await invoices.apply_late_fees(db, school_id, day)
    await audit(
        db,
        "fees.late_fees.run",
        target_type="school",
        target_id=school_id,
        school_id=school_id,
        changes={"on": day.isoformat(), "invoices_changed": n},
    )
    return {"invoices_changed": n}


L_W = "fees.late_fee.waive"


class WaiveIn(BaseModel):
    reason: str = Field(min_length=5, max_length=300)
    # paise to take off; all the late fee charged so far when left out
    amount: int | None = Field(default=None, ge=0, le=10**11)
    # no more late fee builds up on this invoice
    stop_further: bool = False


@router.post("/invoices/{invoice_id}/late-fee/waive", dependencies=[require(L_W)])
async def waive_late_fee(
    invoice_id: uuid.UUID, body: WaiveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Take late fee off an invoice, with the reason; kept in the waiver list and the audit."""
    not_during_support(actor)
    inv = await db.get(Invoice, invoice_id, with_for_update=True)
    if inv is None:
        raise NotFound(code="record.not_found")
    await visibility.get_visible(db, actor, L_W, inv.student_id)
    inv = await invoices.waive_late_fee(
        db, inv, body.amount, body.reason, body.stop_further, actor.account_id
    )
    return invoices.invoice_out(inv)


@router.get("/late-fee-waivers", dependencies=[require(I_R)])
async def list_waivers(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    student_id: uuid.UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, object]:
    """Late fee waived by hand: which invoice, how much, why and by whom."""
    _school(actor, I_R, school_id)
    stmt = select(LateFeeWaiver).where(LateFeeWaiver.school_id == school_id)
    if student_id:
        stmt = stmt.where(LateFeeWaiver.student_id == student_id)
    rows, nxt = await _page(db, stmt, LateFeeWaiver.id, cursor, limit)
    numbers = {
        i.id: i.number
        for i in (
            await db.execute(select(Invoice).where(Invoice.id.in_([r.invoice_id for r in rows])))
        ).scalars()
    }
    return {
        "items": [
            {
                "id": str(r.id),
                "invoice_id": str(r.invoice_id),
                "invoice_number": numbers.get(r.invoice_id),
                "student_id": str(r.student_id),
                "amount": r.amount,
                "stop_further": r.stop_further,
                "reason": r.reason,
                "by": str(r.created_by) if r.created_by else None,
                "on": school_date(r.created_at).isoformat(),
            }
            for r in rows
        ],
        "next_cursor": nxt,
    }


# Payments -----------------------------------------------------------------------------


class PaymentIn(BaseModel):
    student_id: uuid.UUID
    amount: int = Field(gt=0, le=10**11)
    method: Literal["cash", "cheque", "upi", "card"]
    reference: str | None = Field(default=None, max_length=80)
    payer_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=150)
    received_on: date | None = None
    whole_family: bool = False


class ChequeIn(BaseModel):
    whole_family: bool = False


async def _payment(db: TenantDB, actor: Actor, payment_id: uuid.UUID, code: str) -> Payment:
    pay = await payments.get(db, payment_id)
    await visibility.get_visible(db, actor, code, pay.student_id)
    return pay


@router.post("/payments", status_code=201, dependencies=[require(P_C)])
async def collect_payment(
    body: PaymentIn, request: Request, response: Response, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Money taken at the counter. Cash, UPI and card count at once; a cheque waits to clear.
    With an Idempotency-Key header, the same payment sent again gets the first receipt back
    (200); a UPI, card or cheque reference already on a receipt is refused (409)."""
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, P_C, body.student_id)
    idem = await Idempotency.begin(
        db, request, actor.account_id, "fees.payment", body.model_dump(mode="json")
    )
    if idem is not None and (first := await idem.earlier()) is not None:
        earlier = await db.get(Payment, first)
        if earlier is not None:
            response.status_code = 200
            return payments.payment_out(earlier)
    if body.received_on and body.received_on > school_today():
        raise ValidationFailed("A payment can't be dated in the future", code="fees.future_date")
    s = await fees_settings(request, db, actor, student.school_id)
    pay = await payments.collect(
        db,
        student,
        body.amount,
        body.method,
        body.reference,
        body.payer_name,
        body.received_on,
        body.whole_family,
        s,
        actor.account_id,
    )
    if idem is not None:
        await idem.remember(pay.id)
    return payments.payment_out(pay)


@router.get("/payments", dependencies=[require(I_R)])
async def list_payments(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    on: date | None = None,
    status: str | None = None,
    start: date | None = None,
    end: date | None = None,
    method: str | None = None,
    cancel_pending: bool = False,
    cursor: str | None = None,
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, object]:
    """One page of receipts, oldest first. Follow next_cursor for the rest. cancel_pending
    gives only receipts someone has asked to cancel, for a second person to decide."""
    _school(actor, I_R, school_id)
    stmt = select(Payment).where(Payment.school_id == school_id)
    if on:
        stmt = stmt.where(Payment.received_on == on)
    if start:
        stmt = stmt.where(Payment.received_on >= start)
    if end:
        stmt = stmt.where(Payment.received_on <= end)
    if status:
        stmt = stmt.where(Payment.status == status)
    if method:
        stmt = stmt.where(Payment.method == method)
    if cancel_pending:
        stmt = stmt.where(Payment.cancel_requested_by.is_not(None), Payment.status != "cancelled")
    rows, nxt = await _page(db, stmt, Payment.id, cursor, limit)
    return {"items": [payments.payment_out(p) for p in rows], "next_cursor": nxt}


@router.get("/payments/{payment_id}", dependencies=[require(I_R)])
async def get_payment(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    return payments.payment_out(await _payment(db, actor, payment_id, I_R))


@router.get("/payments/{payment_id}/receipt.pdf", dependencies=[require(I_R)])
async def receipt(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    pay = await _payment(db, actor, payment_id, I_R)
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


@router.post("/payments/{payment_id}/clear", dependencies=[require(P_C)])
async def clear(
    payment_id: uuid.UUID, body: ChequeIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    pay = await _payment(db, actor, payment_id, P_C)
    return payments.payment_out(
        await payments.clear_cheque(db, pay, body.whole_family, actor.account_id)
    )


@router.post("/payments/{payment_id}/bounce", dependencies=[require(P_R)])
async def bounce(
    payment_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    pay = await _payment(db, actor, payment_id, P_R)
    await db.refresh(pay, with_for_update=True)
    s = await fees_settings(request, db, actor, pay.school_id)
    return payments.payment_out(await payments.bounce(db, pay, actor.account_id, s))


P_X = "fees.payment.cancel"


class CancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class CancelDecideIn(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=300)


@router.post("/payments/{payment_id}/cancel", dependencies=[require(P_X)])
async def cancel_receipt(
    payment_id: uuid.UUID, body: CancelIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Cancel a receipt entered by mistake. Where the school asks for two people, this only
    asks; someone else approves with /cancel/decide."""
    not_during_support(actor)
    pay = await _payment(db, actor, payment_id, P_X)
    await db.refresh(pay, with_for_update=True)
    s = await fees_settings(request, db, actor, pay.school_id)
    return payments.payment_out(await payments.cancel(db, pay, body.reason, s, actor.account_id))


@router.post("/payments/{payment_id}/cancel/decide", dependencies=[require(P_X)])
async def decide_cancel_receipt(
    payment_id: uuid.UUID, body: CancelDecideIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    pay = await _payment(db, actor, payment_id, P_X)
    await db.refresh(pay, with_for_update=True)
    return payments.payment_out(
        await payments.decide_cancel(db, pay, body.approve, body.note, actor.account_id)
    )


# Online payments and refunds ----------------------------------------------------------

G_M = "fees.gateway.manage"


class GatewayIn(BaseModel):
    school_id: uuid.UUID
    provider: Literal["razorpay", "fake"]
    key_id: str = Field(min_length=4, max_length=80)
    key_secret: str = Field(min_length=8, max_length=200)
    webhook_secret: str = Field(min_length=8, max_length=200)


class OnlineOrderIn(BaseModel):
    student_id: uuid.UUID
    amount: int | None = Field(default=None, gt=0, le=10**11)
    whole_family: bool = False


class RefundIn(BaseModel):
    amount: int = Field(gt=0, le=10**11)
    reason: str = Field(min_length=3, max_length=300)
    # Give back a refundable head, like a caution deposit, without reopening other dues.
    head_id: uuid.UUID | None = None


@router.put("/gateway-account", dependencies=[require(G_M)])
async def save_gateway(body: GatewayIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """The school's own merchant keys. They are stored encrypted and never shown again."""
    not_during_support(actor)
    _school(actor, G_M, body.school_id)
    acc = await online.set_account(
        db,
        actor.org_id,
        body.school_id,
        body.provider,
        body.key_id,
        body.key_secret,
        body.webhook_secret,
        actor.account_id,
    )
    return {
        **online.account_out(acc),
        "webhook_path": f"/api/v1/fees/webhooks/{acc.provider}/{actor.org_id}",
    }


@router.get("/gateway-account", dependencies=[require(G_M)])
async def show_gateway(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    _school(actor, G_M, school_id)
    rows = await db.execute(select(GatewayAccount).where(GatewayAccount.school_id == school_id))
    return {"items": [online.account_out(a) for a in rows.scalars()]}


@router.post("/online/orders", status_code=201, dependencies=[require(P_C)])
async def staff_order(
    body: OnlineOrderIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """An order for a parent to pay at checkout, made by the office."""
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, P_C, body.student_id)
    s = await fees_settings(request, db, actor, student.school_id)
    return await online.start_order(
        db, student, body.amount, body.whole_family, s, actor.account_id
    )


@router.post("/payments/{payment_id}/refund", status_code=201, dependencies=[require(P_R)])
async def refund_payment(
    payment_id: uuid.UUID, body: RefundIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    pay = await _payment(db, actor, payment_id, P_R)
    head = None
    if body.head_id:
        head = await db.get(FeeHead, body.head_id)
        if head is None or head.school_id != pay.school_id:
            raise NotFound(code="record.not_found")
    return online.refund_out(
        await online.refund(db, pay, body.amount, body.reason, actor.account_id, head)
    )


@router.get("/refunds", dependencies=[require(I_R)])
async def list_refunds(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    cursor: str | None = None,
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, object]:
    """One page of refunds, oldest first, each with the receipt it came from."""
    _school(actor, I_R, school_id)
    rows, nxt = await _page(
        db, select(FeeRefund).where(FeeRefund.school_id == school_id), FeeRefund.id, cursor, limit
    )
    pays = {
        p.id: p
        for p in (
            await db.execute(select(Payment).where(Payment.id.in_([r.payment_id for r in rows])))
        ).scalars()
    }
    out = []
    for r in rows:
        p = pays.get(r.payment_id)
        out.append(
            {
                **online.refund_out(r),
                "receipt_number": p.receipt_number if p else None,
                "student_id": str(p.student_id) if p else None,
            }
        )
    return {"items": out, "next_cursor": nxt}


# Year end and reconciliation ----------------------------------------------------------

yearend.register()


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=3, max_length=300)


@router.post("/years/{year_id}/carry-forward", dependencies=[require(I_G)])
async def carry_forward(
    year_id: uuid.UUID,
    to_year_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Brings this year's open dues into the next year. A dry run only counts them."""
    not_during_support(actor)
    old, new = await db.get(AcademicYear, year_id), await db.get(AcademicYear, to_year_id)
    if old is None or new is None:
        raise NotFound(code="record.not_found")
    _school(actor, I_G, old.school_id)
    out = await yearend.carry_forward(db, old, new, dry_run)
    if dry_run:
        await audit(
            db,
            "fees.carry_forward.previewed",
            target_type="academic_year",
            target_id=old.id,
            school_id=old.school_id,
            changes={"to_year_id": str(new.id), **_counts(out)},
        )
    return out


def _counts(out: dict[str, Any]) -> dict[str, Any]:
    """The plain figures of a job's answer, for its audit row."""
    return {k: v for k, v in out.items() if isinstance(v, int | float | str | bool)}


@router.post("/reconcile", dependencies=[require(P_R)])
async def run_reconcile(
    school_id: uuid.UUID, on: date, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """The nightly check, run by hand for one day."""
    not_during_support(actor)
    _school(actor, P_R, school_id)

    async def settings_for(sid: uuid.UUID) -> FeesSettings:
        return await fees_settings(request, db, actor, sid)

    out = await reconcile.reconcile_school(db, school_id, on, settings_for)
    await audit(
        db,
        "fees.reconcile.run",
        target_type="school",
        target_id=school_id,
        school_id=school_id,
        changes={"on": on.isoformat(), **_counts(out)},
    )
    return out


def _issue_out(r: ReconIssue) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "kind": r.kind,
        "on_date": r.on_date.isoformat(),
        "payment_id": str(r.payment_id) if r.payment_id else None,
        "gateway_order_id": str(r.gateway_order_id) if r.gateway_order_id else None,
        "detail": r.detail,
        "resolved": r.resolved_at is not None,
        "resolution": r.resolution,
    }


@router.get("/recon-issues", dependencies=[require(I_R)])
async def list_issues(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    open_only: bool = True,
    cursor: str | None = None,
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    stmt = select(ReconIssue).where(ReconIssue.school_id == school_id)
    if open_only:
        stmt = stmt.where(ReconIssue.resolved_at.is_(None))
    rows, nxt = await _page(db, stmt, ReconIssue.id, cursor, limit)
    return {"items": [_issue_out(r) for r in rows], "next_cursor": nxt}


@router.post("/recon-issues/{issue_id}/resolve", dependencies=[require(P_R)])
async def resolve_issue(
    issue_id: uuid.UUID, body: ResolveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    from datetime import UTC, datetime

    not_during_support(actor)
    row = await db.get(ReconIssue, issue_id)
    if row is None:
        raise NotFound(code="record.not_found")
    _school(actor, P_R, row.school_id)
    row.resolved_at = datetime.now(UTC)
    row.resolution = body.resolution
    row.updated_by = actor.account_id
    await db.flush()
    await audit(
        db,
        "fees.recon_issue.resolved",
        target_type="recon_issue",
        target_id=row.id,
        school_id=row.school_id,
        changes={
            "kind": row.kind,
            "on_date": row.on_date.isoformat(),
            "resolution": row.resolution,
        },
    )
    return _issue_out(row)


@router.post("/bank-statement/match", dependencies=[require(I_R)])
async def match_bank_statement(
    school_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Pairs a bank statement (CSV, sent as the body) with the school's receipts. Changes
    nothing; cheques it finds are cleared one by one with the usual button."""
    _school(actor, I_R, school_id)
    raw = await request.body()
    out = await bank.match(db, school_id, raw)
    await audit(
        db,
        "fees.bank_statement.matched",
        target_type="school",
        target_id=school_id,
        school_id=school_id,
        changes={"bytes": len(raw), **_counts(out)},
    )
    return out


# UPI AutoPay ----------------------------------------------------------------------------


@router.get("/mandates", dependencies=[require(I_R)])
async def list_mandates(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    cursor: str | None = None,
    limit: int = Query(200, ge=1, le=500),
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    rows, nxt = await _page(
        db,
        select(FeeMandate).where(FeeMandate.school_id == school_id),
        FeeMandate.id,
        cursor,
        limit,
    )
    return {"items": [autopay.mandate_out(m) for m in rows], "next_cursor": nxt}


@router.post("/mandates/{mandate_id}/cancel", dependencies=[require(G_M)])
async def cancel_mandate(
    mandate_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    m = await db.get(FeeMandate, mandate_id)
    if m is None:
        raise NotFound(code="record.not_found")
    _school(actor, G_M, m.school_id)
    return autopay.mandate_out(await autopay.cancel(db, m, actor.account_id))


@router.post("/autopay/run", dependencies=[require(G_M)])
async def run_autopay(
    school_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    on: date | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """The daily AutoPay run by hand: tells tomorrow's charges and takes today's. A dry run
    only counts them. Another day than today only in test mode."""
    not_during_support(actor)
    _school(actor, G_M, school_id)
    s = await fees_settings(request, db, actor, school_id)
    today = datetime.now(IST).date()
    day = on or today
    if day != today and not (dry_run or autopay.test_mode(s.online_provider)):
        raise ValidationFailed("AutoPay charges only for today", code="fees.autopay_day")

    async def settings_for(sid: uuid.UUID) -> FeesSettings:
        return await fees_settings(request, db, actor, sid)

    out = await autopay.run(db, school_id, day, settings_for, dry_run)
    await audit(
        db,
        "fees.autopay.run",
        target_type="school",
        target_id=school_id,
        school_id=school_id,
        changes={"on": day.isoformat(), "dry_run": dry_run, **_counts(out)},
    )
    return out


# Reports --------------------------------------------------------------------------------

R_R = "fees.report.read"


async def _report(
    db: TenantDB, actor: Actor, response: Response, report: str, p: dict[str, Any], bg: bool
) -> Any:
    """The report now, or with background=true from a job (202) the starter downloads."""
    if bg:
        school = p.get("school_id") or p.get("school")
        return await job_actor.start(
            db,
            actor,
            response,
            fee_jobs.REPORT,
            {**{k: v for k, v in p.items() if k != "school"}, "report": report},
            uuid.UUID(str(school)),
        )
    data, name, _summary = await fee_jobs.report_file(db, actor, report, p)
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/reports/day-book", dependencies=[require(R_R)])
async def report_day_book(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    on: date | None = None,
    background: bool = False,
) -> Any:
    _school(actor, R_R, school_id)
    p = {"school_id": str(school_id), "on": (on or school_today()).isoformat()}
    return await _report(db, actor, response, "day_book", p, background)


@router.get("/reports/collection", dependencies=[require(R_R)])
async def report_collection(
    school_id: uuid.UUID,
    start: date,
    end: date,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    background: bool = False,
) -> Any:
    _school(actor, R_R, school_id)
    if end < start or (end - start).days > 400:
        raise ValidationFailed("Pick up to about a year, start first", code="fees.range")
    p = {"school_id": str(school_id), "start": start.isoformat(), "end": end.isoformat()}
    return await _report(db, actor, response, "collection", p, background)


@router.get("/reports/defaulters", dependencies=[require(R_R)])
async def report_defaulters(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    as_of: date | None = None,
    min_days: int = 0,
    background: bool = False,
) -> Any:
    _school(actor, R_R, school_id)
    p = {
        "school_id": str(school_id),
        "as_of": (as_of or school_today()).isoformat(),
        "min_days": min_days,
    }
    return await _report(db, actor, response, "defaulters", p, background)


@router.get("/reports/rte-claim", dependencies=[require(R_R)])
async def report_rte(
    year_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    background: bool = False,
) -> Any:
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, R_R, year.school_id)
    s = await fees_settings(request, db, actor, year.school_id)
    p = {"year_id": str(year.id), "cap": s.rte_claim_cap_per_child, "school": str(year.school_id)}
    return await _report(db, actor, response, "rte_claim", p, background)
