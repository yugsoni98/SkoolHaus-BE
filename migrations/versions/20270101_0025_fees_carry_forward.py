"""fees: dues carried into the next academic year; reconciliation issues keyed per school

Revision ID: 0025
Revises: 0024
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoice", sa.Column("carried_to_year_id", U, sa.ForeignKey("academic_year.id")))
    op.create_index("ix_invoice_carried_to", "invoice", ["carried_to_year_id"])
    # 0024 keyed issues without the school, so one school's issue hid another's
    op.add_column("recon_issue", sa.Column("ref", sa.String(80), nullable=False, server_default=""))
    op.drop_constraint(
        "uq_recon_issue_kind_gateway_order_id_payment_id_on_date", "recon_issue", type_="unique"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_recon_issue ON recon_issue "
        "(school_id, kind, ref, on_date, gateway_order_id, payment_id) NULLS NOT DISTINCT"
    )


def downgrade() -> None:
    op.execute("DROP INDEX uq_recon_issue")
    op.drop_column("recon_issue", "ref")
    # the old key can't hold issues from two schools on one day; keep the first of each
    op.execute("ALTER TABLE recon_issue NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "DELETE FROM recon_issue a USING recon_issue b WHERE a.ctid > b.ctid "
        "AND a.kind = b.kind AND a.on_date = b.on_date "
        "AND a.gateway_order_id IS NOT DISTINCT FROM b.gateway_order_id "
        "AND a.payment_id IS NOT DISTINCT FROM b.payment_id"
    )
    op.execute("ALTER TABLE recon_issue FORCE ROW LEVEL SECURITY")
    op.create_unique_constraint(
        "uq_recon_issue_kind_gateway_order_id_payment_id_on_date",
        "recon_issue",
        ["kind", "gateway_order_id", "payment_id", "on_date"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index("ix_invoice_carried_to", table_name="invoice")
    op.drop_column("invoice", "carried_to_year_id")
