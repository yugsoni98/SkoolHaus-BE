"""platform: organisation, school, tenant_route with row-level security

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _audit_cols() -> list[sa.Column[object]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", pg.UUID(as_uuid=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "organisation",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", pg.JSONB(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("default_language", sa.String(10), nullable=False),
        sa.Column("timezone", sa.String(40), nullable=False),
        *_audit_cols(),
    )
    enable_tenant_rls("organisation", column="id")

    op.create_table(
        "school",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("organisation.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", pg.JSONB(), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("udise_code", sa.String(20), nullable=True),
        sa.Column(
            "board_affiliations", pg.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("address", pg.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        *_audit_cols(),
        sa.UniqueConstraint("org_id", "code"),
    )
    op.create_index("ix_school_org_id", "school", ["org_id"])
    enable_tenant_rls("school")

    op.create_table(
        "tenant_route",
        sa.Column("org_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("database_key", sa.String(40), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("tenant_route")
    disable_tenant_rls("school")
    op.drop_table("school")
    disable_tenant_rls("organisation")
    op.drop_table("organisation")
