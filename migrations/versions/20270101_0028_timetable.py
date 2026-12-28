"""timetable: bell schedules, rooms, timetables, slots and substitutions

Revision ID: 0028
Revises: 0027
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("bell_schedule", "room", "timetable", "timetable_slot", "substitution")


def upgrade() -> None:
    op.create_table(
        "bell_schedule",
        *tenant_cols(),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("days", J, nullable=False),
        sa.Column("periods", J, nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        *stamps(),
    )
    op.create_table(
        "room",
        *tenant_cols(),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("capacity", sa.Integer()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *stamps(),
        sa.UniqueConstraint("school_id", "code"),
    )
    op.create_table(
        "timetable",
        *tenant_cols(),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("bell_schedule_id", U, sa.ForeignKey("bell_schedule.id"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="draft"),
        sa.Column("generated_at", TS),
        sa.Column("unplaced", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("published_at", TS),
        *stamps(),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_timetable_published ON timetable (year_id) "
        "WHERE status = 'published'"
    )
    op.create_table(
        "timetable_slot",
        *tenant_cols(),
        sa.Column(
            "timetable_id",
            U,
            sa.ForeignKey("timetable.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("section_id", U, sa.ForeignKey("section.id"), nullable=False),
        sa.Column("day", sa.SmallInteger(), nullable=False),
        sa.Column("period", sa.SmallInteger(), nullable=False),
        sa.Column("subject_id", U, sa.ForeignKey("subject.id"), nullable=False),
        sa.Column("group_id", U),
        sa.Column("teacher_id", U, sa.ForeignKey("user_account.id")),
        sa.Column("room_id", U, sa.ForeignKey("room.id")),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        *stamps(),
        sa.UniqueConstraint("timetable_id", "section_id", "day", "period", "subject_id"),
        sa.CheckConstraint("day BETWEEN 0 AND 6", name="day_range"),
        sa.CheckConstraint("period BETWEEN 1 AND 16", name="period_range"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_slot_teacher ON timetable_slot "
        "(timetable_id, teacher_id, day, period) WHERE teacher_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_slot_room ON timetable_slot "
        "(timetable_id, room_id, day, period) WHERE room_id IS NOT NULL"
    )
    op.create_table(
        "substitution",
        *tenant_cols(),
        sa.Column("on_date", sa.Date(), nullable=False),
        sa.Column("section_id", U, sa.ForeignKey("section.id"), nullable=False),
        sa.Column("period", sa.SmallInteger(), nullable=False),
        sa.Column("slot_id", U, sa.ForeignKey("timetable_slot.id", ondelete="SET NULL")),
        sa.Column("absent_teacher_id", U, sa.ForeignKey("user_account.id")),
        sa.Column("substitute_id", U, sa.ForeignKey("user_account.id"), nullable=False),
        sa.Column("reason", sa.String(200)),
        *stamps(),
        sa.UniqueConstraint("on_date", "section_id", "period"),
        sa.UniqueConstraint("on_date", "substitute_id", "period"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
