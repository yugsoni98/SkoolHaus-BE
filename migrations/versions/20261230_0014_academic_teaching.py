"""academic: teaching_assignment and promotion_map

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "teaching_assignment",
        *tenant_cols(),
        sa.Column(
            "year_id",
            U,
            sa.ForeignKey("academic_year.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False),
        sa.Column(
            "section_id",
            U,
            sa.ForeignKey("section.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("subject_id", U, sa.ForeignKey("subject.id"), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        *stamps(),
        sa.CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="dates"),
    )
    op.execute(
        "CREATE INDEX ix_teaching_open ON teaching_assignment (account_id) "
        "WHERE valid_until IS NULL"
    )
    op.create_table(
        "promotion_map",
        *tenant_cols(),
        sa.Column(
            "from_year_id", U, sa.ForeignKey("academic_year.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "to_year_id",
            U,
            sa.ForeignKey("academic_year.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "from_class_id", U, sa.ForeignKey("school_class.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "to_class_id", U, sa.ForeignKey("school_class.id", ondelete="CASCADE"), nullable=True
        ),  # empty: students leave the school
        sa.Column("leaves", sa.Boolean(), nullable=False),
        *stamps(),
        sa.UniqueConstraint("to_year_id", "from_class_id"),
    )
    for t in ("teaching_assignment", "promotion_map"):
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in ("promotion_map", "teaching_assignment"):
        disable_tenant_rls(t)
        op.drop_table(t)
