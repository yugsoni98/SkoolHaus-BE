"""access: permission catalogue, role, role_permission, role_assignment

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

U = pg.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)


def _stamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "permission",
        sa.Column("code", sa.String(80), primary_key=True),
        sa.Column("module_key", sa.String(32), nullable=False),
        sa.Column("description", sa.String(200), nullable=False),
        sa.Column("sensitive", sa.Boolean(), nullable=False),
        sa.Column("synced_at", TS, server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "role",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, sa.ForeignKey("organisation.id"), nullable=False, index=True),
        sa.Column("name", pg.JSONB(), nullable=False),
        sa.Column("template_key", sa.String(40)),
        sa.Column("system", sa.Boolean(), nullable=False),
        sa.Column("mfa_required", sa.Boolean(), nullable=False),
        *_stamps(),
        sa.Column("created_by", U),
        sa.Column("updated_by", U),
        sa.UniqueConstraint("org_id", "template_key"),
    )
    op.create_table(
        "role_permission",
        sa.Column("role_id", U, sa.ForeignKey("role.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("code", sa.String(80), sa.ForeignKey("permission.code"), primary_key=True),
        sa.Column("org_id", U, sa.ForeignKey("organisation.id"), nullable=False, index=True),
        *_stamps(),
    )
    op.create_table(
        "role_assignment",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, sa.ForeignKey("organisation.id"), nullable=False, index=True),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("role_id", U, sa.ForeignKey("role.id"), nullable=False, index=True),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("school_ids", pg.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("valid_from", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("valid_until", TS),
        sa.Column("granted_by", U),
        *_stamps(),
        sa.CheckConstraint(
            "scope_type IN ('organisation', 'schools', 'sections', 'children', 'self')",
            name="scope_type",
        ),
    )
    for table in ("role", "role_permission", "role_assignment"):
        enable_tenant_rls(table)


def downgrade() -> None:
    for table in ("role_assignment", "role_permission", "role"):
        disable_tenant_rls(table)
        op.drop_table(table)
    op.drop_table("permission")
