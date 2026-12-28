"""academic: calendar_entry

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "calendar_entry",
        *tenant_cols(),
        sa.Column(
            "year_id",
            U,
            sa.ForeignKey("academic_year.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", J, nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("class_ids", J, nullable=False, server_default=empty_list()),
        sa.Column("section_ids", J, nullable=False, server_default=empty_list()),
        sa.Column("repeats_yearly", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("note", sa.String(300), nullable=True),
        *stamps(),
        sa.CheckConstraint("end_date >= start_date", name="dates"),
    )
    op.create_index(
        "ix_calendar_entry_school_dates", "calendar_entry", ["school_id", "start_date", "end_date"]
    )
    enable_tenant_rls("calendar_entry")


def downgrade() -> None:
    disable_tenant_rls("calendar_entry")
    op.drop_table("calendar_entry")
