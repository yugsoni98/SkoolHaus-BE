"""files and number sequences

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "file_object",
        *tenant_cols(school=False),
        sa.Column("school_id", U, nullable=True, index=True),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.String(40), nullable=False),
        sa.Column("original_name", sa.String(200), nullable=True),
        sa.Column("scan_status", sa.String(12), nullable=False, server_default="clean"),
        *stamps(),
    )
    op.create_table(
        "id_sequence",
        *tenant_cols(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_value", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("school_id", "kind", "year"),
    )
    for t in ("file_object", "id_sequence"):
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in ("id_sequence", "file_object"):
        disable_tenant_rls(t)
        op.drop_table(t)
