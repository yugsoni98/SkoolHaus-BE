"""exams: supplementary exam marks

Revision ID: 0031
Revises: 0030
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "supplementary_mark",
        *tenant_cols(),
        sa.Column(
            "plan_id",
            U,
            sa.ForeignKey("assessment_plan.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("subject", sa.String(20), nullable=False),
        sa.Column("marks", sa.Numeric(6, 2)),
        sa.Column("max_marks", sa.Numeric(6, 2), nullable=False),
        sa.Column("absent", sa.Boolean(), nullable=False, server_default=sa.false()),
        *stamps(),
        sa.UniqueConstraint("plan_id", "student_id", "subject"),
    )
    enable_tenant_rls("supplementary_mark")


def downgrade() -> None:
    disable_tenant_rls("supplementary_mark")
    op.drop_table("supplementary_mark")
