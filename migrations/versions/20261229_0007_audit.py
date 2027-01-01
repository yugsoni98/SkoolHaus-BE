"""audit: partitioned, hash-chained audit_event that the app can only insert into and read;
security_log for sign-in events with no organisation

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-29
"""

from collections.abc import Sequence

from alembic import op

from migrations.rls import enable_tenant_rls

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE audit_event (
            id uuid NOT NULL,
            org_id uuid NOT NULL,
            occurred_at timestamptz NOT NULL,
            actor_account_id uuid,
            actor_kind varchar(16) NOT NULL,
            impersonated_by uuid,
            action varchar(80) NOT NULL,
            target_type varchar(40),
            target_id varchar(64),
            changes jsonb NOT NULL DEFAULT '{}'::jsonb,
            ip varchar(45),
            user_agent varchar(300),
            request_id varchar(64),
            seq bigint NOT NULL,
            prev_hash char(64) NOT NULL,
            hash char(64) NOT NULL,
            PRIMARY KEY (id, occurred_at)
        ) PARTITION BY RANGE (occurred_at)
    """)
    op.execute("CREATE TABLE audit_event_default PARTITION OF audit_event DEFAULT")
    op.execute("CREATE INDEX ix_audit_org_seq ON audit_event (org_id, seq DESC)")
    op.execute("CREATE INDEX ix_audit_org_time ON audit_event (org_id, occurred_at DESC)")
    op.execute("CREATE INDEX ix_audit_org_target ON audit_event (org_id, target_type, target_id)")
    enable_tenant_rls("audit_event")

    # Nobody edits or deletes audit rows. The only exception is the owner role running a
    # maintenance job that has said so for its own transaction.
    op.execute("""
        CREATE FUNCTION audit_event_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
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
        CREATE TRIGGER audit_event_no_change BEFORE UPDATE OR DELETE ON audit_event
        FOR EACH ROW EXECUTE FUNCTION audit_event_immutable()
    """)
    op.execute("""
        CREATE TRIGGER audit_event_no_truncate BEFORE TRUNCATE ON audit_event
        FOR EACH STATEMENT EXECUTE FUNCTION audit_event_immutable()
    """)

    # Monthly partitions, made ahead of time by a scheduled job running as the app role.
    op.execute("""
        CREATE FUNCTION audit_add_month(month date) RETURNS text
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
    op.execute("REVOKE ALL ON FUNCTION audit_add_month(date) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION audit_add_month(date) TO skoolhaus_app")
    for offset in range(0, 3):
        op.execute(
            f"SELECT audit_add_month((date_trunc('month', now()) "
            f"+ interval '{offset} month')::date)"
        )

    op.execute("""
        CREATE TABLE security_log (
            id uuid PRIMARY KEY,
            occurred_at timestamptz NOT NULL DEFAULT now(),
            kind varchar(40) NOT NULL,
            subject_hash char(64),
            ip varchar(45),
            user_agent varchar(300),
            request_id varchar(64),
            detail jsonb NOT NULL DEFAULT '{}'::jsonb
        )
    """)
    op.execute("CREATE INDEX ix_security_log_time ON security_log (occurred_at DESC)")
    op.execute("CREATE INDEX ix_security_log_subject ON security_log (subject_hash, occurred_at)")

    for table in ("audit_event", "audit_event_default", "security_log"):
        op.execute(f"REVOKE ALL ON {table} FROM skoolhaus_app")
    op.execute("GRANT SELECT, INSERT ON audit_event TO skoolhaus_app")
    op.execute("GRANT INSERT ON security_log TO skoolhaus_app")


def downgrade() -> None:
    op.execute("DROP TABLE security_log")
    op.execute("DROP TABLE audit_event")  # drops its partitions and triggers
    op.execute("DROP FUNCTION audit_add_month(date)")
    op.execute("DROP FUNCTION audit_event_immutable()")
