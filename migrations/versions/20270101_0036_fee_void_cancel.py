"""fees: voided invoices, cancelled receipts (with a second person's approval) and the
reason for an invoice raised by hand

Revision ID: 0036
Revises: 0033
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, U

revision: str = "0036"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoice", sa.Column("note", sa.String(300)))
    op.add_column("invoice", sa.Column("void_reason", sa.String(300)))
    op.add_column("invoice", sa.Column("voided_by", U))
    op.add_column("invoice", sa.Column("voided_at", TS))
    op.add_column("payment", sa.Column("cancel_reason", sa.String(300)))
    op.add_column("payment", sa.Column("cancel_requested_by", U))
    op.add_column("payment", sa.Column("cancel_requested_at", TS))
    op.add_column("payment", sa.Column("cancelled_by", U))
    op.add_column("payment", sa.Column("cancelled_at", TS))


def downgrade() -> None:
    for col in ("cancelled_at", "cancelled_by", "cancel_requested_at", "cancel_requested_by"):
        op.drop_column("payment", col)
    op.drop_column("payment", "cancel_reason")
    for col in ("voided_at", "voided_by", "void_reason", "note"):
        op.drop_column("invoice", col)
