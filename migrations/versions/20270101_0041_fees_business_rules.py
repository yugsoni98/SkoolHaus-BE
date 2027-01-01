"""fees: whole-family cheques, clearing and bounce days, late-fee waivers, exact instalment
splits, concession amounts per code, refunds of a refundable head and their undoing

Revision ID: 0041
Revises: 0040
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _all_tenants(sql: str, *tables: str) -> None:
    """The owner role is bound by row-level security too, so a backfill would see no rows:
    lift it for the tables one statement reads and writes, then put it back."""
    for t in tables:
        op.execute(f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
    op.execute(sql)
    for t in tables:
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    # A cheque taken for the whole family settles every child's dues when it clears. The days
    # it cleared or bounced are kept, so a day's collection never changes afterwards.
    op.add_column(
        "payment", sa.Column("whole_family", sa.Boolean, nullable=False, server_default="false")
    )
    op.add_column("payment", sa.Column("cleared_on", sa.Date))
    op.add_column("payment", sa.Column("bounced_on", sa.Date))
    _all_tenants(
        "UPDATE payment SET cleared_on = received_on "
        "WHERE method <> 'cheque' AND status IN ('cleared', 'refunded')",
        "payment",
    )
    _all_tenants(
        "UPDATE payment SET cleared_on = (updated_at AT TIME ZONE 'Asia/Kolkata')::date "
        "WHERE method = 'cheque' AND status IN ('cleared', 'refunded')",
        "payment",
    )
    _all_tenants(
        "UPDATE payment p SET bounced_on = COALESCE("
        "(SELECT j.on FROM journal j WHERE j.source_id = p.id AND j.source_type = 'bounce' "
        "ORDER BY j.on LIMIT 1), (p.updated_at AT TIME ZONE 'Asia/Kolkata')::date) "
        "WHERE p.status = 'bounced'",
        "payment",
        "journal",
    )

    # Late fee taken off by hand, and whether it may build up again on the invoice.
    op.add_column(
        "invoice", sa.Column("late_fee_waived", sa.BigInteger, nullable=False, server_default="0")
    )
    op.add_column(
        "invoice",
        sa.Column("late_fee_stopped", sa.Boolean, nullable=False, server_default="false"),
    )
    op.create_table(
        "late_fee_waiver",
        *tenant_cols(),
        sa.Column("invoice_id", U, sa.ForeignKey("invoice.id", ondelete="CASCADE"), nullable=False),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("amount", sa.BigInteger, nullable=False),
        sa.Column("stop_further", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("reason", sa.String(300), nullable=False),
        *stamps(),
    )
    op.create_index("ix_late_fee_waiver_invoice_id", "late_fee_waiver", ["invoice_id"])
    enable_tenant_rls("late_fee_waiver")

    # How much each concession took off a line, so the RTE claim counts only the RTE part.
    op.add_column(
        "invoice_line",
        sa.Column("concession_detail", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    _all_tenants(
        "UPDATE invoice_line SET concession_detail = "
        "jsonb_build_object(concession_codes->>0, concession) "
        "WHERE jsonb_array_length(concession_codes) = 1 AND concession > 0",
        "invoice_line",
    )

    # Instalments share a fee by weight: 40/30/30, or 1 each for twelve equal months.
    op.add_column("fee_instalment", sa.Column("weight", sa.Integer))
    _all_tenants("UPDATE fee_instalment SET weight = percent", "fee_instalment")
    op.alter_column("fee_instalment", "weight", nullable=False)

    # A refund of a refundable head (a caution deposit) names the head; what a refund took
    # off is kept so a failed refund can be put back exactly.
    op.add_column("fee_refund", sa.Column("head_id", U, sa.ForeignKey("fee_head.id")))
    op.add_column(
        "fee_refund",
        sa.Column("detail", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("fee_refund", "detail")
    op.drop_column("fee_refund", "head_id")
    op.drop_column("fee_instalment", "weight")
    op.drop_column("invoice_line", "concession_detail")
    disable_tenant_rls("late_fee_waiver")
    op.drop_table("late_fee_waiver")
    op.drop_column("invoice", "late_fee_stopped")
    op.drop_column("invoice", "late_fee_waived")
    for col in ("bounced_on", "cleared_on", "whole_family"):
        op.drop_column("payment", col)
