"""people: staff_profile, staff_check

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "staff_profile",
        *tenant_cols(school=False),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, unique=True),
        sa.Column("employee_code", sa.String(40), nullable=False),
        sa.Column("designation", sa.String(80), nullable=False),
        sa.Column("department", sa.String(80)),
        sa.Column("main_school_id", U, sa.ForeignKey("school.id"), nullable=False, index=True),
        sa.Column("joined_on", sa.Date(), nullable=False),
        sa.Column("employment_type", sa.String(16), nullable=False),
        sa.Column("qualifications", J, nullable=False, server_default=empty_list()),
        sa.Column("can_teach", J, nullable=False, server_default=empty_list()),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("left_on", sa.Date()),
        sa.Column("leaving_reason", sa.String(200)),
        *stamps(),
        sa.UniqueConstraint("org_id", "employee_code"),
    )
    op.create_table(
        "staff_check",
        *tenant_cols(school=False),
        sa.Column(
            "staff_id",
            U,
            sa.ForeignKey("staff_profile.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("done_on", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date()),
        sa.Column("result", sa.String(12), nullable=False),
        sa.Column("reference", sa.String(100)),
        sa.Column("file_id", U, sa.ForeignKey("file_object.id")),
        sa.Column("note", sa.String(300)),
        *stamps(),
    )
    for t in ("staff_profile", "staff_check"):
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in ("staff_check", "staff_profile"):
        disable_tenant_rls(t)
        op.drop_table(t)
