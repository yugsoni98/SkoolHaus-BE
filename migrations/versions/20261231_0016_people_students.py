"""people: student, enrolment, elective_choice

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("student", "enrolment", "elective_choice")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_table(
        "student",
        *tenant_cols(),
        sa.Column("person_id", U, sa.ForeignKey("person.id"), nullable=False, index=True),
        sa.Column("admission_number", sa.String(40), nullable=False),
        sa.Column("admission_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="enrolled"),
        sa.Column("pen", sa.String(20)),
        sa.Column("apaar_id", sa.String(12)),
        sa.Column("aadhaar_enc", sa.Text()),
        sa.Column("aadhaar_last4", sa.String(4)),
        sa.Column("name_as_aadhaar", sa.String(150)),
        sa.Column("mother_tongue", sa.String(10)),
        sa.Column("social_category", sa.String(8)),
        sa.Column("minority", sa.String(12)),
        sa.Column("bpl", sa.Boolean()),
        sa.Column("aay", sa.Boolean()),
        sa.Column("ews", sa.Boolean()),
        sa.Column("cwsn", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("impairment_code", sa.Integer()),
        sa.Column("disability_percent", sa.Integer()),
        sa.Column("disability_certificate", sa.Boolean()),
        sa.Column("blood_group", sa.String(4)),
        sa.Column("indian_national", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("out_of_school", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("photo_file_id", U),
        sa.Column("search_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("custom", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("left_on", sa.Date()),
        sa.Column("leaving_reason", sa.String(200)),
        *stamps(),
        sa.UniqueConstraint("school_id", "admission_number"),
        sa.CheckConstraint(
            "disability_percent IS NULL OR disability_percent BETWEEN 0 AND 100",
            name="disability_percent",
        ),
    )
    op.execute("CREATE INDEX ix_student_search ON student USING gin (search_text gin_trgm_ops)")
    op.execute(
        "CREATE UNIQUE INDEX uq_student_apaar ON student (org_id, apaar_id) "
        "WHERE apaar_id IS NOT NULL"
    )
    op.execute("CREATE INDEX ix_student_pen ON student (org_id, pen) WHERE pen IS NOT NULL")
    op.create_table(
        "enrolment",
        *tenant_cols(),
        sa.Column(
            "student_id",
            U,
            sa.ForeignKey("student.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("class_id", U, sa.ForeignKey("school_class.id"), nullable=False, index=True),
        sa.Column("section_id", U, sa.ForeignKey("section.id"), nullable=False, index=True),
        sa.Column("roll_number", sa.Integer()),
        sa.Column("house_id", U, sa.ForeignKey("house.id")),
        sa.Column("stream_id", U, sa.ForeignKey("stream.id")),
        sa.Column("medium", sa.String(8)),
        sa.Column("rte", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("previous_status", sa.String(16)),
        sa.Column("joined_on", sa.Date(), nullable=False),
        sa.Column("left_on", sa.Date()),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("result", sa.String(16)),
        sa.Column("marks_percent", sa.Numeric(5, 2)),
        sa.Column("days_attended", sa.Integer()),
        sa.Column("board_reference", sa.String(100)),
        sa.Column("section_history", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        *stamps(),
        sa.UniqueConstraint("student_id", "year_id"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_enrolment_roll ON enrolment (section_id, roll_number) "
        "WHERE roll_number IS NOT NULL"
    )
    op.create_table(
        "elective_choice",
        *tenant_cols(),
        sa.Column(
            "enrolment_id",
            U,
            sa.ForeignKey("enrolment.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "class_subject_id",
            U,
            sa.ForeignKey("class_subject.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("enrolment_id", "class_subject_id"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
