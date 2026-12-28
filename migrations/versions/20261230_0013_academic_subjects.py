"""academic: subject, subject_group, class_subject

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("class_subject", "subject_group", "subject")


def upgrade() -> None:
    op.create_table(
        "subject",
        *tenant_cols(school=False),
        sa.Column("school_id", U, nullable=True, index=True),  # empty = whole organisation
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("board_code", sa.String(20), nullable=True),
        sa.Column("name", J, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("language_code", sa.String(8), sa.ForeignKey("language.code"), nullable=True),
        sa.Column("indian_language", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        *stamps(),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_subject_code ON subject (org_id, "
        "COALESCE(school_id, '00000000-0000-0000-0000-000000000000'::uuid), code)"
    )
    op.create_table(
        "subject_group",
        *tenant_cols(),
        sa.Column(
            "class_id",
            U,
            sa.ForeignKey("school_class.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("name", J, nullable=False),
        sa.Column("min_choose", sa.Integer(), nullable=False),
        sa.Column("max_choose", sa.Integer(), nullable=False),
        sa.Column("weight_hint", J, nullable=True),
        *stamps(),
        sa.UniqueConstraint("class_id", "key"),
        sa.CheckConstraint("min_choose >= 0 AND max_choose >= min_choose", name="choose"),
    )
    op.create_table(
        "class_subject",
        *tenant_cols(),
        sa.Column(
            "class_id",
            U,
            sa.ForeignKey("school_class.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("subject_id", U, sa.ForeignKey("subject.id"), nullable=False),
        sa.Column("requirement", sa.String(12), nullable=False),
        sa.Column(
            "group_id", U, sa.ForeignKey("subject_group.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("language_slot", sa.String(4), nullable=True),
        sa.Column("periods_per_week", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("assessed", sa.String(8), nullable=False, server_default="marks"),
        sa.Column("section_ids", J, nullable=False, server_default=empty_list()),
        sa.Column("stream_ids", J, nullable=False, server_default=empty_list()),
        *stamps(),
        sa.UniqueConstraint("class_id", "subject_id"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in TABLES:
        disable_tenant_rls(t)
        op.drop_table(t)
