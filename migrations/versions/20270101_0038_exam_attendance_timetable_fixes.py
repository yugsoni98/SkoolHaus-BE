"""exams, attendance and timetable fixes: who entered marks on a sheet, second-person
approval of supplementary marks, voided registers and draft copies of a live timetable

Revision ID: 0038
Revises: 0033
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U

revision: str = "0038"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Everyone who entered or changed a mark on the sheet; none of them may approve it.
    op.add_column(
        "mark_sheet",
        sa.Column("editors", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    # A supplementary mark counts only once a second person approves it. Marks recorded
    # before this change already counted, so they stay approved.
    op.add_column(
        "supplementary_mark",
        sa.Column("status", sa.String(10), nullable=False, server_default="approved"),
    )
    op.alter_column("supplementary_mark", "status", server_default="entered")
    op.add_column(
        "supplementary_mark",
        sa.Column("editors", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("supplementary_mark", sa.Column("approved_by", U))
    op.add_column("supplementary_mark", sa.Column("approved_at", TS))
    # A register taken by mistake is voided, not deleted, so the record stays.
    op.add_column("attendance_session", sa.Column("voided_at", TS))
    op.add_column("attendance_session", sa.Column("voided_by", U))
    op.add_column("attendance_session", sa.Column("void_reason", sa.String(300)))
    # Changes to a published timetable go into a draft copy of it.
    op.add_column(
        "timetable",
        sa.Column("based_on_id", U, sa.ForeignKey("timetable.id", ondelete="SET NULL")),
    )


def downgrade() -> None:
    op.drop_column("timetable", "based_on_id")
    for c in ("void_reason", "voided_by", "voided_at"):
        op.drop_column("attendance_session", c)
    for c in ("approved_at", "approved_by", "editors", "status"):
        op.drop_column("supplementary_mark", c)
    op.drop_column("mark_sheet", "editors")
