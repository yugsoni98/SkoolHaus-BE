"""audit search: each audit row records its school, with indexes for the audit screen's
filters; a read-only function for the SkoolHaus team to page through security_log

Revision ID: 0035
Revises: 0034
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Older rows keep no school; their hashes are unchanged (school_id joins the hash only
    # when it is set).
    op.execute("ALTER TABLE audit_event ADD COLUMN school_id uuid")
    op.execute("CREATE INDEX ix_audit_org_school ON audit_event (org_id, school_id, seq DESC)")
    op.execute(
        "CREATE INDEX ix_audit_org_actor ON audit_event (org_id, actor_account_id, seq DESC)"
    )

    # The app role still can't read security_log directly. The team console reads it through
    # this function, a page at a time, newest first.
    op.execute("""
        CREATE FUNCTION security_log_page(
            before_at timestamptz, before_id uuid, kind_prefix text,
            since timestamptz, until timestamptz, lim integer
        ) RETURNS SETOF security_log
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT * FROM security_log s
            WHERE (before_at IS NULL OR (s.occurred_at, s.id) < (before_at, before_id))
              AND (kind_prefix IS NULL OR s.kind LIKE kind_prefix || '%')
              AND (since IS NULL OR s.occurred_at >= since)
              AND (until IS NULL OR s.occurred_at < until)
            ORDER BY s.occurred_at DESC, s.id DESC
            LIMIT least(greatest(lim, 1), 500)
        $$
    """)
    op.execute(
        "REVOKE ALL ON FUNCTION security_log_page(timestamptz, uuid, text, timestamptz, "
        "timestamptz, integer) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION security_log_page(timestamptz, uuid, text, timestamptz, "
        "timestamptz, integer) TO classhive_app"
    )


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION security_log_page(timestamptz, uuid, text, timestamptz, timestamptz, "
        "integer)"
    )
    op.execute("DROP INDEX ix_audit_org_actor")
    op.execute("DROP INDEX ix_audit_org_school")
    op.execute("ALTER TABLE audit_event DROP COLUMN school_id")
