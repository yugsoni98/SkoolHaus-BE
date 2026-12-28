"""academic: stream, house, school_class, section

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("section", "school_class", "house", "stream")


def upgrade() -> None:
    op.create_table(
        "stream",
        *tenant_cols(),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", J, nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        *stamps(),
        sa.UniqueConstraint("school_id", "code"),
    )
    op.create_table(
        "house",
        *tenant_cols(),
        sa.Column("name", J, nullable=False),
        sa.Column("colour", sa.String(7), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        *stamps(),
    )
    op.create_table(
        "school_class",
        *tenant_cols(),
        sa.Column(
            "year_id",
            U,
            sa.ForeignKey("academic_year.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("grade_level", sa.String(8), sa.ForeignKey("grade_level.code"), nullable=False),
        sa.Column("name", J, nullable=False),
        sa.Column("board", sa.String(16), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="open"),
        *stamps(),
        sa.UniqueConstraint("year_id", "grade_level", "board"),
    )
    op.create_table(
        "section",
        *tenant_cols(),
        sa.Column(
            "year_id",
            U,
            sa.ForeignKey("academic_year.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "class_id",
            U,
            sa.ForeignKey("school_class.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(20), nullable=False),
        sa.Column("display_name", J, nullable=False),
        sa.Column("normal_limit", sa.Integer(), nullable=False),
        sa.Column("hard_limit", sa.Integer(), nullable=False),
        sa.Column("stream_id", U, sa.ForeignKey("stream.id"), nullable=True),
        sa.Column("medium", sa.String(8), nullable=True),
        sa.Column("room", sa.String(40), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="open"),
        sa.Column("custom", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        *stamps(),
        sa.UniqueConstraint("class_id", "name"),
        sa.CheckConstraint("normal_limit <= hard_limit", name="limits"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in TABLES:
        disable_tenant_rls(t)
        op.drop_table(t)
