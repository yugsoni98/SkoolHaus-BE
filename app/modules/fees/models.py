"""Fee heads and structures, concessions, invoices, payments, the ledger and the gateway.
Every amount is whole paise."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, SchoolScoped, TimestampMixin

Paise = BigInteger


class FeeHead(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "fee_head"
    __table_args__ = (UniqueConstraint("school_id", "code"),)

    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[dict[str, str]]
    kind: Mapped[str] = mapped_column(String(16))
    refundable: Mapped[bool] = mapped_column(default=False)
    one_time: Mapped[bool] = mapped_column(default=False)
    taxable: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)


class FeeStructure(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "fee_structure"

    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    grade_levels: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft, approved
    approval_reference: Mapped[str | None] = mapped_column(String(120), default=None)
    approved_on: Mapped[date | None] = mapped_column(default=None)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(default=None)


class FeeStructureLine(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "fee_structure_line"
    __table_args__ = (UniqueConstraint("structure_id", "head_id"),)

    structure_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fee_structure.id", ondelete="CASCADE"), index=True
    )
    head_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fee_head.id"))
    amount: Mapped[int] = mapped_column(Paise)


class FeeInstalment(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "fee_instalment"

    structure_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fee_structure.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(60))
    due_on: Mapped[date]
    percent: Mapped[int] = mapped_column(Integer)  # as shown; the split goes by weight
    # The instalment's share against the others' weights: 40/30/30, or 1 each for equal months.
    weight: Mapped[int] = mapped_column(Integer)


class LateFeeRule(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "late_fee_rule"

    structure_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fee_structure.id", ondelete="CASCADE"), unique=True
    )
    grace_days: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(8))  # flat, per_day
    amount: Mapped[int] = mapped_column(Paise)
    cap: Mapped[int] = mapped_column(Paise)


class Concession(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "concession"
    __table_args__ = (UniqueConstraint("school_id", "code"),)

    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(8))  # percent, amount
    value: Mapped[int] = mapped_column(BigInteger)  # percent 0-100, or paise per instalment
    head_kinds: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    needs_approval: Mapped[bool] = mapped_column(default=True)
    active: Mapped[bool] = mapped_column(default=True)


class StudentConcession(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "student_concession"
    __table_args__ = (UniqueConstraint("student_id", "concession_id", "year_id"),)

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    concession_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("concession.id"))
    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"))
    status: Mapped[str] = mapped_column(String(12), default="pending")
    reason: Mapped[str] = mapped_column(String(300))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    decision_note: Mapped[str | None] = mapped_column(String(300), default=None)


class Journal(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "journal"

    on: Mapped[date]
    memo: Mapped[str] = mapped_column(String(200))
    source_type: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[uuid.UUID] = mapped_column(index=True)


class JournalLine(IdMixin, SchoolScoped, Base):
    __tablename__ = "journal_line"

    journal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("journal.id", ondelete="CASCADE"), index=True
    )
    account: Mapped[str] = mapped_column(String(80), index=True)
    debit: Mapped[int] = mapped_column(Paise, default=0)
    credit: Mapped[int] = mapped_column(Paise, default=0)
    student_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)


class Invoice(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "invoice"
    __table_args__ = (
        UniqueConstraint("school_id", "number"),
        # One live invoice per pupil and instalment; a voided one (say, for the time a pupil
        # was away) doesn't stop the instalment being billed again once they are back.
        Index(
            "uq_invoice_student_id_instalment_id",
            "student_id",
            "instalment_id",
            unique=True,
            postgresql_where=text("status <> 'cancelled'"),
        ),
    )

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    structure_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("fee_structure.id"), default=None
    )
    instalment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("fee_instalment.id"), default=None
    )
    number: Mapped[str] = mapped_column(String(40))
    label: Mapped[str] = mapped_column(String(80))
    issued_on: Mapped[date]
    due_on: Mapped[date]
    status: Mapped[str] = mapped_column(
        String(12), default="open"
    )  # open, part_paid, paid, cancelled
    gross: Mapped[int] = mapped_column(Paise, default=0)
    concession: Mapped[int] = mapped_column(Paise, default=0)
    late_fee: Mapped[int] = mapped_column(Paise, default=0)
    paid: Mapped[int] = mapped_column(Paise, default=0)
    carried_to_year_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("academic_year.id"), default=None
    )
    note: Mapped[str | None] = mapped_column(String(300), default=None)  # why it was raised
    late_fee_waived: Mapped[int] = mapped_column(Paise, default=0)
    late_fee_stopped: Mapped[bool] = mapped_column(default=False)  # no more late fee builds up
    void_reason: Mapped[str | None] = mapped_column(String(300), default=None)
    voided_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    voided_at: Mapped[datetime | None] = mapped_column(default=None)

    @property
    def due(self) -> int:
        return self.gross - self.concession + self.late_fee - self.paid


class InvoiceLine(IdMixin, SchoolScoped, Base):
    __tablename__ = "invoice_line"

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoice.id", ondelete="CASCADE"), index=True
    )
    head_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("fee_head.id"), default=None)
    head_code: Mapped[str] = mapped_column(String(20))
    gross: Mapped[int] = mapped_column(Paise)
    concession: Mapped[int] = mapped_column(Paise, default=0)
    concession_codes: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    # paise taken off by each concession code
    concession_detail: Mapped[dict[str, Any]] = mapped_column(
        server_default=text("'{}'::jsonb"), default=dict
    )


class Payment(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "payment"
    __table_args__ = (
        UniqueConstraint("school_id", "receipt_number"),
        # A reference already on a receipt is looked up each time one is taken (migration 0052).
        Index(
            "ix_payment_reference_key",
            "school_id",
            "method",
            text("upper(trim(reference))"),
            postgresql_where=text("reference IS NOT NULL"),
        ),
    )

    receipt_number: Mapped[str] = mapped_column(String(40))
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    payer_name: Mapped[str | None] = mapped_column(String(150), default=None)
    method: Mapped[str] = mapped_column(String(8))  # cash, cheque, upi, card, online
    amount: Mapped[int] = mapped_column(Paise)
    received_on: Mapped[date]
    reference: Mapped[str | None] = mapped_column(String(80), default=None)
    # pending, cleared, bounced, refunded, cancelled
    status: Mapped[str] = mapped_column(String(12))
    unallocated: Mapped[int] = mapped_column(Paise, default=0)
    refunded: Mapped[int] = mapped_column(Paise, default=0)
    gateway_order_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    whole_family: Mapped[bool] = mapped_column(default=False)  # a cheque for every child
    cleared_on: Mapped[date | None] = mapped_column(default=None)
    bounced_on: Mapped[date | None] = mapped_column(default=None)
    provider_payment_id: Mapped[str | None] = mapped_column(String(60), default=None, unique=True)
    # A receipt entered by mistake is cancelled, not refunded; with two people, one asks
    # and another approves.
    cancel_reason: Mapped[str | None] = mapped_column(String(300), default=None)
    cancel_requested_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(default=None)
    cancelled_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    cancelled_at: Mapped[datetime | None] = mapped_column(default=None)


class PaymentAllocation(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "payment_allocation"

    payment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("payment.id", ondelete="CASCADE"), index=True
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice.id"), index=True)
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"))
    amount: Mapped[int] = mapped_column(Paise)


class GatewayAccount(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """A school's own merchant account. Both secrets are stored encrypted."""

    __tablename__ = "gateway_account"
    __table_args__ = (UniqueConstraint("school_id", "provider"),)

    provider: Mapped[str] = mapped_column(String(16))
    key_id: Mapped[str] = mapped_column(String(80))
    key_secret: Mapped[str]
    webhook_secret: Mapped[str]
    active: Mapped[bool] = mapped_column(default=True)


class GatewayOrder(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "gateway_order"

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_order_id: Mapped[str] = mapped_column(String(60), unique=True)
    amount: Mapped[int] = mapped_column(Paise)
    whole_family: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(12), default="created")  # created, paid, expired
    payment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payment.id"), default=None)
    expires_at: Mapped[datetime]


class WebhookInbox(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "webhook_inbox"
    __table_args__ = (UniqueConstraint("org_id", "provider", "event_id"),)

    provider: Mapped[str] = mapped_column(String(16))
    event_id: Mapped[str] = mapped_column(String(80))
    event: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict[str, Any]]
    status: Mapped[str] = mapped_column(String(20), default="received")
    error: Mapped[str | None] = mapped_column(String(200), default=None)
    processed_at: Mapped[datetime | None] = mapped_column(default=None)


class FeeRefund(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "fee_refund"

    payment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payment.id"), index=True)
    amount: Mapped[int] = mapped_column(Paise)
    reason: Mapped[str] = mapped_column(String(300))
    method: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12))  # pending, done, failed
    provider_refund_id: Mapped[str | None] = mapped_column(String(60), unique=True, default=None)
    # Set for the refund of a refundable head, like a caution deposit: no dues reopen.
    head_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("fee_head.id"), default=None)
    # What the refund took: {"credit": paise, "allocations": [{invoice_id, student_id, amount}]}
    detail: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)


class LateFeeWaiver(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """Late fee taken off an invoice by hand: who, how much and why."""

    __tablename__ = "late_fee_waiver"

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoice.id", ondelete="CASCADE"), index=True
    )
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    amount: Mapped[int] = mapped_column(Paise)
    stop_further: Mapped[bool] = mapped_column(default=False)
    reason: Mapped[str] = mapped_column(String(300))


class ReconIssue(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "recon_issue"

    kind: Mapped[str] = mapped_column(String(30))
    ref: Mapped[str] = mapped_column(String(80), default="")  # the gateway's payment id
    on_date: Mapped[date]
    gateway_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("gateway_order.id"), default=None
    )
    payment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payment.id"), default=None)
    detail: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    resolved_at: Mapped[datetime | None] = mapped_column(default=None)
    resolution: Mapped[str | None] = mapped_column(String(300), default=None)


class FeeMandate(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """A parent's standing UPI AutoPay instruction: on the charge day each month the school
    takes what is due, up to the cap the parent approved. Each charge is told to the parent
    a day ahead, as the e-mandate rules ask."""

    __tablename__ = "fee_mandate"

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    account_id: Mapped[uuid.UUID]  # the guardian who set it up
    provider: Mapped[str] = mapped_column(String(16))
    provider_mandate_id: Mapped[str] = mapped_column(String(60), unique=True)
    max_amount: Mapped[int] = mapped_column(Paise)
    charge_day: Mapped[int] = mapped_column(Integer)
    whole_family: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending, active, cancelled
    notice_for: Mapped[date | None] = mapped_column(default=None)  # the charge date told ahead
    notice_amount: Mapped[int | None] = mapped_column(Paise, default=None)
    last_charged_on: Mapped[date | None] = mapped_column(default=None)
    last_result: Mapped[str | None] = mapped_column(String(40), default=None)
