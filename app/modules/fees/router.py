"""/api/v1/fees: heads, structures, concessions, invoices, payments and reports."""

import uuid
from datetime import date, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound, ValidationFailed
from app.modules.academic.models import AcademicYear
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.fees import (
    concessions,
    invoices,
    ledger,
    online,
    payments,
    reconcile,
    reports,
    structures,
    yearend,
)
from app.modules.fees.models import (
    Concession,
    FeeHead,
    FeeRefund,
    FeeStructure,
    GatewayAccount,
    Invoice,
    InvoiceLine,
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
    if body.name is not None:
        h.name = body.name
    if body.active is not None:
        h.active = body.active
    await db.flush()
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
    body: StudentConcessionIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await db.get(Student, body.student_id)
    if student is None:
        raise NotFound(code="record.not_found")
    _school(actor, C_Q, student.school_id)
    return concessions.out(await concessions.request(db, body, actor.account_id))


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
            db, row, body.approve, body.note, actor.account_id, s.concession_needs_two_people
        )
    )


# Invoices -----------------------------------------------------------------------------


@router.post("/invoices/generate", dependencies=[require(I_G)])
async def generate(
    year_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    up_to: date | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    not_during_support(actor)
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, I_G, year.school_id)
    s = await fees_settings(request, db, actor, year.school_id)
    return await invoices.generate(
        db, year, up_to or date.today() + timedelta(days=30), dry_run, s, actor.account_id
    )


@router.get("/invoices", dependencies=[require(I_R)])
async def list_invoices(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    status: str | None = None,
    overdue: bool = False,
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    stmt = select(Invoice).where(Invoice.school_id == school_id)
    if status:
        stmt = stmt.where(Invoice.status == status)
    if overdue:
        stmt = stmt.where(Invoice.status.in_(("open", "part_paid")), Invoice.due_on < date.today())
    rows = (await db.execute(stmt.order_by(Invoice.due_on, Invoice.number).limit(500))).scalars()
    return {"items": [invoices.invoice_out(i) for i in rows]}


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


@router.post("/late-fees/run", dependencies=[require(I_G)])
async def run_late_fees(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB, on: date | None = None
) -> dict[str, Any]:
    not_during_support(actor)
    _school(actor, I_G, school_id)
    return {"invoices_changed": await invoices.apply_late_fees(db, school_id, on or date.today())}


# Payments -----------------------------------------------------------------------------


class PaymentIn(BaseModel):
    student_id: uuid.UUID
    amount: int = Field(gt=0, le=10**11)
    method: Literal["cash", "cheque", "upi", "card"]
    reference: str | None = Field(default=None, max_length=80)
    payer_name: str | None = Field(default=None, max_length=150)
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
    body: PaymentIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Money taken at the counter. Cash, UPI and card count at once; a cheque waits to clear."""
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, P_C, body.student_id)
    if body.received_on and body.received_on > date.today():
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
    return payments.payment_out(pay)


@router.get("/payments", dependencies=[require(I_R)])
async def list_payments(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    on: date | None = None,
    status: str | None = None,
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    stmt = select(Payment).where(Payment.school_id == school_id)
    if on:
        stmt = stmt.where(Payment.received_on == on)
    if status:
        stmt = stmt.where(Payment.status == status)
    rows = await db.execute(stmt.order_by(Payment.received_on, Payment.receipt_number).limit(500))
    return {"items": [payments.payment_out(p) for p in rows.scalars()]}


@router.get("/payments/{payment_id}", dependencies=[require(I_R)])
async def get_payment(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    return payments.payment_out(await _payment(db, actor, payment_id, I_R))


@router.get("/payments/{payment_id}/receipt.pdf", dependencies=[require(I_R)])
async def receipt(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    pay = await _payment(db, actor, payment_id, I_R)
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
async def bounce(payment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    pay = await _payment(db, actor, payment_id, P_R)
    return payments.payment_out(await payments.bounce(db, pay, actor.account_id))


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
    return online.refund_out(
        await online.refund(db, pay, body.amount, body.reason, actor.account_id)
    )


@router.get("/refunds", dependencies=[require(I_R)])
async def list_refunds(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    rows = await db.execute(
        select(FeeRefund)
        .where(FeeRefund.school_id == school_id)
        .order_by(FeeRefund.created_at.desc())
        .limit(500)
    )
    return {"items": [online.refund_out(r) for r in rows.scalars()]}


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
    return await yearend.carry_forward(db, old, new, dry_run)


@router.post("/reconcile", dependencies=[require(P_R)])
async def run_reconcile(
    school_id: uuid.UUID, on: date, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """The nightly check, run by hand for one day."""
    not_during_support(actor)
    _school(actor, P_R, school_id)

    async def settings_for(sid: uuid.UUID) -> FeesSettings:
        return await fees_settings(request, db, actor, sid)

    return await reconcile.reconcile_school(db, school_id, on, settings_for)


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
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB, open_only: bool = True
) -> dict[str, object]:
    _school(actor, I_R, school_id)
    stmt = select(ReconIssue).where(ReconIssue.school_id == school_id)
    if open_only:
        stmt = stmt.where(ReconIssue.resolved_at.is_(None))
    rows = await db.execute(stmt.order_by(ReconIssue.on_date.desc()).limit(500))
    return {"items": [_issue_out(r) for r in rows.scalars()]}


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
    return _issue_out(row)


# Reports --------------------------------------------------------------------------------

R_R = "fees.report.read"


def _csv(body: str, name: str) -> Response:
    return Response(
        body.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/reports/day-book", dependencies=[require(R_R)])
async def report_day_book(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB, on: date | None = None
) -> Response:
    _school(actor, R_R, school_id)
    day = on or date.today()
    body, _ = await reports.day_book(db, school_id, day)
    return _csv(body, f"day-book-{day.isoformat()}.csv")


@router.get("/reports/collection", dependencies=[require(R_R)])
async def report_collection(
    school_id: uuid.UUID, start: date, end: date, actor: CurrentActor, db: TenantDB
) -> Response:
    _school(actor, R_R, school_id)
    if end < start or (end - start).days > 400:
        raise ValidationFailed("Pick up to about a year, start first", code="fees.range")
    body, _ = await reports.collection(db, school_id, start, end)
    return _csv(body, f"collection-{start.isoformat()}-to-{end.isoformat()}.csv")


@router.get("/reports/defaulters", dependencies=[require(R_R)])
async def report_defaulters(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    as_of: date | None = None,
    min_days: int = 0,
) -> Response:
    _school(actor, R_R, school_id)
    day = as_of or date.today()
    with_phone = actor.has("people.guardian.read")
    body, _ = await reports.defaulters(db, school_id, day, max(min_days, 0), with_phone)
    return _csv(body, f"defaulters-{day.isoformat()}.csv")


@router.get("/reports/rte-claim", dependencies=[require(R_R)])
async def report_rte(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, R_R, year.school_id)
    body, _ = await reports.rte_claim(db, year)
    return _csv(body, f"rte-claim-{year.name}.csv")
