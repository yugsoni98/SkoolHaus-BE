"""exams: grade scales, plans, components, mark sheets and entries, results, progress card

Revision ID: 0029
Revises: 0028
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "grade_scale",
    "assessment_plan",
    "assessment_component",
    "mark_sheet",
    "mark_entry",
    "exam_result",
    "hpc_entry",
)


def upgrade() -> None:
    op.create_table(
        "grade_scale",
        *tenant_cols(school=False),
        sa.Column("school_id", U, index=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("bands", J, nullable=False),
        *stamps(),
    )
    op.create_table(
        "assessment_plan",
        *tenant_cols(),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("class_id", U, sa.ForeignKey("school_class.id"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("scale_id", U, sa.ForeignKey("grade_scale.id"), nullable=False),
        sa.Column("pass_percent", sa.Numeric(5, 2), nullable=False, server_default="33"),
        sa.Column("pass_each_kind", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("supplementary_max", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("best_of", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(10), nullable=False, server_default="active"),
        sa.Column("published_at", TS),
        *stamps(),
        sa.UniqueConstraint("year_id", "class_id", "name"),
    )
    op.create_table(
        "assessment_component",
        *tenant_cols(),
        sa.Column(
            "plan_id",
            U,
            sa.ForeignKey("assessment_plan.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("code", sa.String(12), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("max_marks", sa.Numeric(6, 2), nullable=False),
        sa.Column("weight", sa.Numeric(5, 2), nullable=False),
        sa.Column("term_id", U, sa.ForeignKey("academic_term.id")),
        sa.Column("position", sa.SmallInteger(), nullable=False, server_default="0"),
        *stamps(),
        sa.UniqueConstraint("plan_id", "code"),
        sa.CheckConstraint("max_marks > 0", name="max_positive"),
    )
    op.create_table(
        "mark_sheet",
        *tenant_cols(),
        sa.Column(
            "component_id",
            U,
            sa.ForeignKey("assessment_component.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("section_id", U, sa.ForeignKey("section.id"), nullable=False),
        sa.Column("subject_id", U, sa.ForeignKey("subject.id"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column("submitted_by", U),
        sa.Column("submitted_at", TS),
        sa.Column("approved_by", U),
        sa.Column("approved_at", TS),
        *stamps(),
        sa.UniqueConstraint("component_id", "section_id", "subject_id"),
    )
    op.create_table(
        "mark_entry",
        *tenant_cols(),
        sa.Column(
            "sheet_id", U, sa.ForeignKey("mark_sheet.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("marks", sa.Numeric(6, 2)),
        sa.Column("absent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("exempt", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("remark", sa.String(200)),
        *stamps(),
        sa.UniqueConstraint("sheet_id", "student_id"),
        sa.CheckConstraint("marks IS NULL OR marks >= 0", name="marks_positive"),
    )
    op.create_table(
        "exam_result",
        *tenant_cols(),
        sa.Column(
            "plan_id", U, sa.ForeignKey("assessment_plan.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("section_id", U, sa.ForeignKey("section.id"), nullable=False),
        sa.Column("subjects", J, nullable=False),
        sa.Column("percent", sa.Numeric(5, 2)),
        sa.Column("grade", sa.String(8)),
        sa.Column("result", sa.String(14), nullable=False),
        sa.Column("missing", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("computed_at", TS, nullable=False),
        sa.Column("published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("remark", sa.String(300)),
        *stamps(),
        sa.UniqueConstraint("plan_id", "student_id"),
    )
    op.create_table(
        "hpc_entry",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False),
        sa.Column("term", sa.SmallInteger(), nullable=False),
        sa.Column("goal", sa.String(24), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("note", sa.String(500)),
        sa.Column("author_id", U),
        *stamps(),
        sa.UniqueConstraint("student_id", "year_id", "term", "goal", "source"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
