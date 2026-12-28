"""people: guardian, student_guardian

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guardian",
        *tenant_cols(school=False),
        sa.Column("person_id", U, sa.ForeignKey("person.id"), nullable=False, index=True),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), unique=True),
        sa.Column("phones", J, nullable=False, server_default=empty_list()),
        sa.Column("email", sa.String(254)),
        sa.Column("occupation", sa.String(100)),
        sa.Column("education_level", sa.String(24)),
        sa.Column("income_band", sa.String(24)),
        sa.Column("address", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        *stamps(),
    )
    op.execute("CREATE INDEX ix_guardian_phones ON guardian USING gin (phones jsonb_path_ops)")
    op.create_table(
        "student_guardian",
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
        sa.Column("relation", sa.String(16), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("can_collect", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("gets_messages", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("gets_fee_messages", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("lives_with", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("restriction", sa.String(300)),
        *stamps(),
        sa.UniqueConstraint("student_id", "guardian_id"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_student_guardian_primary ON student_guardian (student_id) "
        "WHERE is_primary"
    )
    for t in ("guardian", "student_guardian"):
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in ("student_guardian", "guardian"):
        disable_tenant_rls(t)
        op.drop_table(t)
