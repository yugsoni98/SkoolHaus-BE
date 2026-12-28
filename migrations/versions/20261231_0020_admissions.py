"""admissions: cycles, seats, enquiries, applications, events, draws

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, empty_list, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "admission_cycle",
    "seat_plan",
    "enquiry",
    "application",
    "application_event",
    "seat_draw",
)
OBJ = sa.text("'{}'::jsonb")


def _cycle() -> sa.Column[object]:
    return sa.Column(
        "cycle_id",
        U,
        sa.ForeignKey("admission_cycle.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def upgrade() -> None:
    op.create_table(
        "admission_cycle",
        *tenant_cols(),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("opens_on", sa.Date(), nullable=False),
        sa.Column("closes_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="draft"),
        sa.Column("required_documents", J, nullable=False, server_default=empty_list()),
        *stamps(),
        sa.CheckConstraint("closes_on >= opens_on", name="dates"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_admission_cycle_open ON admission_cycle "
        "(school_id, year_id) WHERE status = 'open'"
    )
    op.create_table(
        "seat_plan",
        *tenant_cols(),
        _cycle(),
        sa.Column("grade_level", sa.String(8), nullable=False),
        sa.Column("total_seats", sa.Integer(), nullable=False),
        sa.Column("rte_seats", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rte_reason", sa.String(300)),
        sa.Column("quotas", J, nullable=False, server_default=OBJ),
        *stamps(),
        sa.UniqueConstraint("cycle_id", "grade_level"),
        sa.CheckConstraint("rte_seats >= 0 AND rte_seats <= total_seats", name="rte_seats"),
    )
    op.create_table(
        "enquiry",
        *tenant_cols(),
        _cycle(),
        sa.Column("child_name", sa.String(150), nullable=False),
        sa.Column("birth_date", sa.Date()),
        sa.Column("grade_level", sa.String(8), nullable=False),
        sa.Column("guardian_name", sa.String(150), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("email", sa.String(254)),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="new"),
        sa.Column("follow_up_on", sa.Date()),
        sa.Column("assigned_to", U),
        sa.Column("note", sa.String(500)),
        sa.Column("application_id", U),
        *stamps(),
    )
    op.create_table(
        "application",
        *tenant_cols(),
        _cycle(),
        sa.Column("application_number", sa.String(40), nullable=False),
        sa.Column("grade_level", sa.String(8), nullable=False),
        sa.Column("pool", sa.String(8), nullable=False, server_default="general"),
        sa.Column("child", J, nullable=False, server_default=OBJ),
        sa.Column("guardians", J, nullable=False, server_default=empty_list()),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="submitted"),
        sa.Column("defect_note", sa.String(500)),
        sa.Column("defect_due", sa.Date()),
        sa.Column("reject_reason", sa.String(500)),
        sa.Column("age_years", sa.Integer()),
        sa.Column("age_months", sa.Integer()),
        sa.Column("age_ok", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("age_override_reason", sa.String(300)),
        sa.Column("priority", J, nullable=False, server_default=OBJ),
        sa.Column("assessment", J),
        sa.Column("source", sa.String(12), nullable=False, server_default="staff"),
        sa.Column("student_id", U),
        sa.Column("offered_at", TS),
        *stamps(),
        sa.UniqueConstraint("school_id", "application_number"),
    )
    op.execute(
        "CREATE INDEX ix_application_status ON application (cycle_id, grade_level, pool, status)"
    )
    op.create_table(
        "application_event",
        *tenant_cols(),
        sa.Column(
            "application_id",
            U,
            sa.ForeignKey("application.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("from_status", sa.String(16)),
        sa.Column("to_status", sa.String(16), nullable=False),
        sa.Column("note", sa.String(500)),
        sa.Column("by", U),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "seat_draw",
        *tenant_cols(),
        _cycle(),
        sa.Column("grade_level", sa.String(8), nullable=False),
        sa.Column("pool", sa.String(8), nullable=False),
        sa.Column("seed", sa.String(64), nullable=False),
        sa.Column("method_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("entrants", J, nullable=False, server_default=empty_list()),
        sa.Column("result", J, nullable=False, server_default=empty_list()),
        sa.Column("result_hash", sa.String(64), nullable=False),
        sa.Column("ran_by", U),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("cycle_id", "grade_level", "pool"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
