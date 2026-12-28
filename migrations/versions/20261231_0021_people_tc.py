"""people: transfer_certificate

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "transfer_certificate",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("serial_number", sa.String(40), nullable=False),
        sa.Column("copy", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="issued"),
        sa.Column("fields", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("dues_cleared_by", U),
        sa.Column("reissue_of", U),
        sa.Column("cancel_reason", sa.String(300)),
        *stamps(),
        sa.UniqueConstraint("school_id", "serial_number", "copy"),
    )
    enable_tenant_rls("transfer_certificate")


def downgrade() -> None:
    disable_tenant_rls("transfer_certificate")
    op.drop_table("transfer_certificate")
