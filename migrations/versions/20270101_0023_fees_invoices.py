"""fees: invoices, payments, allocations

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("invoice", "invoice_line", "payment", "payment_allocation")
P = sa.BigInteger()


def upgrade() -> None:
    op.create_table(
        "invoice",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("structure_id", U, sa.ForeignKey("fee_structure.id")),
        sa.Column("instalment_id", U, sa.ForeignKey("fee_instalment.id")),
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="open"),
        sa.Column("gross", P, nullable=False, server_default="0"),
        sa.Column("concession", P, nullable=False, server_default="0"),
        sa.Column("late_fee", P, nullable=False, server_default="0"),
        sa.Column("paid", P, nullable=False, server_default="0"),
        *stamps(),
        sa.UniqueConstraint("school_id", "number"),
        sa.UniqueConstraint("student_id", "instalment_id"),
        sa.CheckConstraint(
            "paid >= 0 AND paid <= gross - concession + late_fee", name="paid_range"
        ),
    )
    op.execute(
        "CREATE INDEX ix_invoice_open ON invoice (student_id, due_on) "
        "WHERE status IN ('open', 'part_paid')"
    )
    op.create_table(
        "invoice_line",
        *tenant_cols(),
        sa.Column(
            "invoice_id",
            U,
            sa.ForeignKey("invoice.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("head_id", U, sa.ForeignKey("fee_head.id")),
        sa.Column("head_code", sa.String(20), nullable=False),
        sa.Column("gross", P, nullable=False),
        sa.Column("concession", P, nullable=False, server_default="0"),
        sa.Column("concession_codes", J, nullable=False, server_default=empty_list()),
    )
    op.create_table(
        "payment",
        *tenant_cols(),
        sa.Column("receipt_number", sa.String(40), nullable=False),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("payer_name", sa.String(150)),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("amount", P, nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("reference", sa.String(80)),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("unallocated", P, nullable=False, server_default="0"),
        sa.Column("refunded", P, nullable=False, server_default="0"),
        sa.Column("gateway_order_id", U),
        sa.Column("provider_payment_id", sa.String(60), unique=True),
        *stamps(),
        sa.UniqueConstraint("school_id", "receipt_number"),
        sa.CheckConstraint("amount > 0", name="amount"),
    )
    op.create_table(
        "payment_allocation",
        *tenant_cols(),
        sa.Column(
            "payment_id",
            U,
            sa.ForeignKey("payment.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("invoice_id", U, sa.ForeignKey("invoice.id"), nullable=False, index=True),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False),
        sa.Column("amount", P, nullable=False),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
