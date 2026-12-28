"""fees: heads, structures, instalments, late rules, concessions, ledger

Revision ID: 0022
Revises: 0021
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "fee_head",
    "fee_structure",
    "fee_structure_line",
    "fee_instalment",
    "late_fee_rule",
    "concession",
    "student_concession",
    "journal",
    "journal_line",
)
P = sa.BigInteger()


def _times() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
    ]


def _structure() -> sa.Column[object]:
    return sa.Column(
        "structure_id",
        U,
        sa.ForeignKey("fee_structure.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def upgrade() -> None:
    op.create_table(
        "fee_head",
        *tenant_cols(),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", J, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("refundable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("one_time", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("taxable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *stamps(),
        sa.UniqueConstraint("school_id", "code"),
    )
    op.create_table(
        "fee_structure",
        *tenant_cols(),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("grade_levels", J, nullable=False, server_default=empty_list()),
        sa.Column("status", sa.String(12), nullable=False, server_default="draft"),
        sa.Column("approval_reference", sa.String(120)),
        sa.Column("approved_on", sa.Date()),
        sa.Column("approved_by", U),
        *stamps(),
    )
    op.create_table(
        "fee_structure_line",
        *tenant_cols(),
        _structure(),
        sa.Column("head_id", U, sa.ForeignKey("fee_head.id"), nullable=False),
        sa.Column("amount", P, nullable=False),
        *_times(),
        sa.UniqueConstraint("structure_id", "head_id"),
        sa.CheckConstraint("amount >= 0", name="amount"),
    )
    op.create_table(
        "fee_instalment",
        *tenant_cols(),
        _structure(),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(60), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("percent", sa.Integer(), nullable=False),
        *_times(),
        sa.CheckConstraint("percent BETWEEN 0 AND 100", name="percent"),
    )
    op.create_table(
        "late_fee_rule",
        *tenant_cols(),
        sa.Column(
            "structure_id",
            U,
            sa.ForeignKey("fee_structure.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("grace_days", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("amount", P, nullable=False),
        sa.Column("cap", P, nullable=False),
        *_times(),
    )
    op.create_table(
        "concession",
        *tenant_cols(),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False),
        sa.Column("head_kinds", J, nullable=False, server_default=empty_list()),
        sa.Column("needs_approval", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *stamps(),
        sa.UniqueConstraint("school_id", "code"),
    )
    op.create_table(
        "student_concession",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("concession_id", U, sa.ForeignKey("concession.id"), nullable=False),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("decided_by", U),
        sa.Column("decision_note", sa.String(300)),
        *stamps(),
        sa.UniqueConstraint("student_id", "concession_id", "year_id"),
    )
    op.create_table(
        "journal",
        *tenant_cols(),
        sa.Column("on", sa.Date(), nullable=False),
        sa.Column("memo", sa.String(200), nullable=False),
        sa.Column("source_type", sa.String(20), nullable=False),
        sa.Column("source_id", U, nullable=False, index=True),
        *stamps(),
    )
    op.create_table(
        "journal_line",
        *tenant_cols(),
        sa.Column(
            "journal_id",
            U,
            sa.ForeignKey("journal.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("account", sa.String(80), nullable=False, index=True),
        sa.Column("debit", P, nullable=False, server_default="0"),
        sa.Column("credit", P, nullable=False, server_default="0"),
        sa.Column("student_id", U, index=True),
        sa.CheckConstraint(
            "debit >= 0 AND credit >= 0 AND (debit = 0 OR credit = 0)", name="one_side"
        ),
    )
    for t in TABLES:
        enable_tenant_rls(t)
    # Journals can't be changed or removed once written: corrections are new journals.
    op.execute(
        "CREATE OR REPLACE FUNCTION journal_append_only() RETURNS trigger AS $$ "
        "BEGIN RAISE EXCEPTION 'journals are append-only'; END $$ LANGUAGE plpgsql"
    )
    for t in ("journal", "journal_line"):
        op.execute(
            f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION journal_append_only()"
        )


def downgrade() -> None:
    for t in ("journal", "journal_line"):
        op.execute(f"DROP TRIGGER IF EXISTS {t}_append_only ON {t}")
    op.execute("DROP FUNCTION IF EXISTS journal_append_only()")
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
