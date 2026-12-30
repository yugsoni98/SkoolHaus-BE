"""platform console: the SkoolHaus team's directory of organisations and its activity log;
school roles lose creating schools and switching modules

Revision ID: 0033
Revises: 0032
Create Date: 2027-01-01
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Onboarding, adding schools and switching modules are the SkoolHaus team's work now.
RETIRED = ("platform.module.manage",)


@contextmanager
def _all_tenants(table: str) -> Iterator[None]:
    """The owner role is bound by row-level security too; lift it for one statement."""
    op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    try:
        yield
    finally:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    # Not tenant data: one row per organisation, read by the SkoolHaus team only, so the
    # console can list organisations without reading across tenants' own tables.
    op.create_table(
        "platform_tenant",
        sa.Column("org_id", U, sa.ForeignKey("organisation.id"), primary_key=True),
        sa.Column("name", J, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("status_reason", sa.String(500)),
        sa.Column("status_changed_at", TS),
        sa.Column("status_changed_by", U),
        sa.Column("owner_contact", sa.String(254)),
        sa.Column("onboarded_by", U),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_platform_tenant_status", "platform_tenant", ["status"])
    with _all_tenants("organisation"):
        op.execute(
            "INSERT INTO platform_tenant (org_id, name, kind, status, created_at, updated_at) "
            "SELECT id, name, kind, status, created_at, now() FROM organisation"
        )
    # Every action of the SkoolHaus team, including reads of an organisation's details.
    # Rows are only added: the app role may insert and read, never change or delete.
    op.create_table(
        "platform_ops_event",
        sa.Column("id", U, primary_key=True),
        sa.Column("operator_id", U, sa.ForeignKey("platform_operator.id"), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("org_id", U, index=True),
        sa.Column("target_type", sa.String(40)),
        sa.Column("target_id", sa.String(80)),
        sa.Column("details", J, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("ip", sa.String(64)),
        sa.Column("request_id", sa.String(64)),
        sa.Column("at", TS, server_default=sa.func.now(), nullable=False, index=True),
    )
    op.execute("REVOKE UPDATE, DELETE ON platform_ops_event FROM PUBLIC")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'classhive_app') THEN "
        "REVOKE UPDATE, DELETE, TRUNCATE ON platform_ops_event FROM classhive_app; END IF; END $$"
    )
    codes = ", ".join(f"'{c}'" for c in RETIRED)
    with _all_tenants("role_permission"):
        op.execute(f"DELETE FROM role_permission WHERE code IN ({codes})")  # noqa: S608
    op.execute(f"DELETE FROM permission WHERE code IN ({codes})")  # noqa: S608
    # Roles' permissions changed: a new permission version drops every cached copy.
    with _all_tenants("user_account"):
        op.execute("UPDATE user_account SET perm_version = perm_version + 1")


def downgrade() -> None:
    op.drop_table("platform_ops_event")
    op.drop_index("ix_platform_tenant_status", table_name="platform_tenant")
    op.drop_table("platform_tenant")
