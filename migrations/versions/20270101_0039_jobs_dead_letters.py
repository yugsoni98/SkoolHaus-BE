"""background jobs a person can follow; failed jobs the SkoolHaus team can retry or dismiss

Revision ID: 0039
Revises: 0038
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Heavy work (invoice runs, the timetable solver, results) runs in the worker; the
    # person who started it follows it here. Only ever read by the account that started it.
    op.create_table(
        "job",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, nullable=False),
        sa.Column("school_id", U),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("params", J, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("result", J),
        sa.Column("file_id", U),
        sa.Column("error", sa.String(500)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", TS),
        sa.Column("finished_at", TS),
    )
    op.create_index("ix_job_org_account", "job", ["org_id", "account_id", "created_at"])
    enable_tenant_rls("job")
    # Who in the SkoolHaus team retried or dismissed a failed job, and when.
    op.add_column("dead_letter", sa.Column("dismissed_at", TS))
    op.add_column("dead_letter", sa.Column("handled_by", U))
    op.add_column("dead_letter", sa.Column("note", sa.String(500)))
    op.create_index(
        "ix_dead_letter_open",
        "dead_letter",
        ["failed_at"],
        postgresql_where=sa.text("replayed_at IS NULL AND dismissed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_dead_letter_open", table_name="dead_letter")
    op.drop_column("dead_letter", "note")
    op.drop_column("dead_letter", "handled_by")
    op.drop_column("dead_letter", "dismissed_at")
    disable_tenant_rls("job")
    op.drop_index("ix_job_org_account", table_name="job")
    op.drop_table("job")
