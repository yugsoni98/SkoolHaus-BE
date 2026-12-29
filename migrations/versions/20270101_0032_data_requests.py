"""people: families' data requests (copy, correction, erasure)

Revision ID: 0032
Revises: 0031
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "data_request",
        *tenant_cols(),
        sa.Column(
            "student_id",
            U,
            sa.ForeignKey("student.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("detail", sa.String(1000)),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("response", sa.String(1000)),
        sa.Column("decided_by", U),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("copy_file_id", U),
        *stamps(),
    )
    enable_tenant_rls("data_request")


def downgrade() -> None:
    disable_tenant_rls("data_request")
    op.drop_table("data_request")
