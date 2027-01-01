"""the database users are now skoolhaus_owner and skoolhaus_app: rewrite the two stored
functions that named the old users, so audit maintenance and new monthly audit
partitions keep working on a database that was renamed in place

Revision ID: 0049
Revises: 0048
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # No rows change, so forced row-level security needs no lifting here.
    op.execute("""
        CREATE OR REPLACE FUNCTION audit_event_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('app.audit_maintenance', true) = 'on'
               AND pg_has_role(session_user, 'skoolhaus_owner', 'MEMBER') THEN
                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                END IF;
                RETURN NEW;  -- NULL for TRUNCATE, which lets it through
            END IF;
            RAISE EXCEPTION 'audit_event rows cannot be changed or deleted'
                USING ERRCODE = 'insufficient_privilege';
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION audit_add_month(month date) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
        DECLARE
            start date := date_trunc('month', month)::date;
            name text := 'audit_event_' || to_char(start, 'YYYYMM');
        BEGIN
            IF to_regclass(name) IS NULL THEN
                EXECUTE format(
                    'CREATE TABLE %I PARTITION OF audit_event FOR VALUES FROM (%L) TO (%L)',
                    name, start, (start + interval '1 month')::date);
                EXECUTE format('REVOKE ALL ON %I FROM skoolhaus_app', name);
            END IF;
            RETURN name;
        END $$
    """)


def downgrade() -> None:
    # The old function bodies named users that no longer exist, so they are not put back.
    pass
