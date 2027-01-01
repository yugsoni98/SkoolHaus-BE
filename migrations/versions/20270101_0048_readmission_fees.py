"""fees for a pupil who comes back: an instalment voided when they left can be billed
again once they are back, so one live invoice per pupil and instalment instead of one
invoice of any status

Revision ID: 0048
Revises: 0047
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
# The merge chains this after 0047.
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # An index change only: no row is updated, so forced row-level security stays as it is.
    op.drop_constraint("uq_invoice_student_id_instalment_id", "invoice", type_="unique")
    op.create_index(
        "uq_invoice_student_id_instalment_id",
        "invoice",
        ["student_id", "instalment_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'cancelled'"),
    )


def downgrade() -> None:
    op.drop_index("uq_invoice_student_id_instalment_id", table_name="invoice")
    # The older rule allows one invoice of any status per instalment: a voided invoice with
    # a live one for the same instalment keeps its history but no longer names the
    # instalment. Row-level security is lifted for the owner only while every school's rows
    # are updated.
    op.execute("ALTER TABLE invoice NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        UPDATE invoice v SET instalment_id = NULL
        WHERE v.status = 'cancelled' AND v.instalment_id IS NOT NULL AND EXISTS (
            SELECT 1 FROM invoice l
            WHERE l.student_id = v.student_id AND l.instalment_id = v.instalment_id
              AND l.id <> v.id AND (l.status <> 'cancelled' OR l.id > v.id)
        )
    """)
    op.execute("ALTER TABLE invoice FORCE ROW LEVEL SECURITY")
    op.create_unique_constraint(
        "uq_invoice_student_id_instalment_id", "invoice", ["student_id", "instalment_id"]
    )
