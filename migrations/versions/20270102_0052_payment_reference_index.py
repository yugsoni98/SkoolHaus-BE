"""an index for finding a payment reference already on a receipt of the school, which is
checked each time a UPI, card or cheque payment is taken

Revision ID: 0052
Revises: 0051
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # No rows change, so forced row-level security needs no lifting here.
    op.execute(
        "CREATE INDEX ix_payment_reference_key ON payment "
        "(school_id, method, upper(trim(reference))) WHERE reference IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_payment_reference_key")
