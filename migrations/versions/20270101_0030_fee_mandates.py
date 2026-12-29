"""fees: UPI AutoPay mandates

Revision ID: 0030
Revises: 0029
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

P = sa.BigInteger()


def upgrade() -> None:
    op.create_table(
        "fee_mandate",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("account_id", U, nullable=False, index=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("provider_mandate_id", sa.String(60), nullable=False, unique=True),
        sa.Column("max_amount", P, nullable=False),
        sa.Column("charge_day", sa.Integer(), nullable=False),
        sa.Column("whole_family", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("notice_for", sa.Date()),
        sa.Column("notice_amount", P),
        sa.Column("last_charged_on", sa.Date()),
        sa.Column("last_result", sa.String(40)),
        *stamps(),
        sa.CheckConstraint("charge_day BETWEEN 1 AND 28", name="fee_mandate_day"),
    )
    enable_tenant_rls("fee_mandate")


def downgrade() -> None:
    disable_tenant_rls("fee_mandate")
    op.drop_table("fee_mandate")
