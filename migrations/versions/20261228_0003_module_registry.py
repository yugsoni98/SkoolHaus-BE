"""modules: catalogue and per-school switches

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "module",
        sa.Column("key", sa.String(32), primary_key=True),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("name", pg.JSONB(), nullable=False),
        sa.Column(
            "synced_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "school_module",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id", pg.UUID(as_uuid=True), sa.ForeignKey("organisation.id"), nullable=False
        ),
        sa.Column("school_id", pg.UUID(as_uuid=True), sa.ForeignKey("school.id"), nullable=False),
        sa.Column("module_key", sa.String(32), sa.ForeignKey("module.key"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settings", pg.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", pg.UUID(as_uuid=True), nullable=True),
        sa.UniqueConstraint("school_id", "module_key"),
    )
    op.create_index("ix_school_module_org_id", "school_module", ["org_id"])
    op.create_index("ix_school_module_school_id", "school_module", ["school_id"])
    op.create_index("ix_school_module_module_key", "school_module", ["module_key"])
    enable_tenant_rls("school_module")


def downgrade() -> None:
    disable_tenant_rls("school_module")
    op.drop_table("school_module")
    op.drop_table("module")
