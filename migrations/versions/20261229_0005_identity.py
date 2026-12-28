"""identity: person, user_account, credential, login_identity, recovery codes, otp, session

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

U = pg.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)


def _stamps(actor: bool = False) -> list[sa.Column[object]]:
    cols: list[sa.Column[object]] = [
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
    ]
    if actor:
        cols += [
            sa.Column("created_by", U, nullable=True),
            sa.Column("updated_by", U, nullable=True),
        ]
    return cols


def _org() -> sa.Column[object]:
    return sa.Column("org_id", U, sa.ForeignKey("organisation.id"), nullable=False, index=True)


def upgrade() -> None:
    op.create_table(
        "person",
        sa.Column("id", U, primary_key=True),
        _org(),
        sa.Column("first_name", sa.String(100), nullable=False),
        sa.Column("middle_name", sa.String(100)),
        sa.Column("last_name", sa.String(100)),
        sa.Column("preferred_language", sa.String(10), nullable=False),
        sa.Column("birth_date", sa.Date()),
        sa.Column("gender", sa.String(20)),
        *_stamps(actor=True),
    )
    op.create_table(
        "user_account",
        sa.Column("id", U, primary_key=True),
        _org(),
        sa.Column("person_id", U, sa.ForeignKey("person.id"), nullable=False, index=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("mfa_required", sa.Boolean(), nullable=False),
        sa.Column("perm_version", sa.Integer(), nullable=False),
        sa.Column("last_sign_in_at", TS),
        sa.Column("locked_until", TS),
        *_stamps(actor=True),
    )
    op.create_table(
        "credential",
        sa.Column("id", U, primary_key=True),
        _org(),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("type", sa.String(12), nullable=False),
        sa.Column("secret", sa.Text(), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False),
        sa.Column("last_used_at", TS),
        sa.Column("last_totp_step", sa.BigInteger()),
        *_stamps(),
        sa.UniqueConstraint("account_id", "type"),
    )
    op.create_table(
        "login_identity",
        sa.Column("id", U, primary_key=True),
        _org(),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("identifier", sa.String(254), nullable=False, index=True),
        sa.Column("verified", sa.Boolean(), nullable=False),
        *_stamps(),
        sa.UniqueConstraint("identifier", "account_id"),
    )
    op.create_table(
        "mfa_recovery_code",
        sa.Column("id", U, primary_key=True),
        _org(),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("used_at", TS),
        *_stamps(),
    )
    op.create_table(
        "otp_challenge",
        sa.Column("id", U, primary_key=True),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("destination", sa.String(254), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("tries", sa.Integer(), nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("used_at", TS),
        sa.Column("payload", pg.JSONB(), nullable=False),
        *_stamps(),
    )
    op.create_table(
        "session",
        sa.Column("id", U, primary_key=True),
        _org(),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("family_id", U, nullable=False, index=True),
        sa.Column("refresh_hash", sa.String(64), unique=True),
        sa.Column("previous_refresh_hash", sa.String(64), index=True),
        sa.Column("device_label", sa.String(120)),
        sa.Column("platform", sa.String(20)),
        sa.Column("first_ip", sa.String(45)),
        sa.Column("last_ip", sa.String(45)),
        sa.Column("signed_in_at", TS, nullable=False),
        sa.Column("last_used_at", TS, nullable=False),
        sa.Column("idle_expires_at", TS, nullable=False),
        sa.Column("absolute_expires_at", TS, nullable=False),
        sa.Column("revoked_at", TS),
        sa.Column("revoked_reason", sa.String(40)),
        sa.Column("impersonated_by", U),
        sa.Column("note", sa.Text()),
        *_stamps(),
    )
    op.create_index(
        "ix_session_active",
        "session",
        ["account_id"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    for table in ("person", "user_account", "credential", "mfa_recovery_code", "session"):
        enable_tenant_rls(table)
    # login_identity: own organisation's rows, plus rows for the exact identifier that the
    # current sign-in transaction is looking up (app.login_identifier, set transaction-locally).
    op.execute("ALTER TABLE login_identity ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE login_identity FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON login_identity "
        "USING (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid "
        "OR identifier = NULLIF(current_setting('app.login_identifier', true), '')) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON login_identity")
    for table in ("session", "mfa_recovery_code", "credential", "user_account", "person"):
        disable_tenant_rls(table)
    op.drop_index("ix_session_active", table_name="session")
    for table in (
        "session",
        "otp_challenge",
        "mfa_recovery_code",
        "login_identity",
        "credential",
        "user_account",
        "person",
    ):
        op.drop_table(table)
