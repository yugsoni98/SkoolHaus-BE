"""people and admissions: one student per application, guardian match flags

Revision ID: 0037
Revises: 0033
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0037"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # An application is admitted once: it can point at one student only.
    op.create_index(
        "uq_application_student",
        "application",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("student_id IS NOT NULL"),
    )
    # Same phone, another name or relation: a new guardian plus a flag for staff.
    op.create_table(
        "guardian_match_flag",
        *tenant_cols(),
        sa.Column(
            "student_id",
            U,
            sa.ForeignKey("student.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "guardian_id",
            U,
            sa.ForeignKey("guardian.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "other_guardian_id",
            U,
            sa.ForeignKey("guardian.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("reason", sa.String(24), nullable=False),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column("resolved_by", U),
        sa.Column("resolved_at", TS),
        *stamps(),
    )
    enable_tenant_rls("guardian_match_flag")


def downgrade() -> None:
    disable_tenant_rls("guardian_match_flag")
    op.drop_table("guardian_match_flag")
    op.drop_index("uq_application_student", table_name="application")
