"""attendance: sessions and marks, absence events, leave, staff days, punch machines

Revision ID: 0026
Revises: 0025
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "attendance_session",
    "attendance_mark",
    "absence_event",
    "leave_request",
    "staff_day",
    "attendance_device",
    "device_user",
    "device_punch",
)


def upgrade() -> None:
    op.create_table(
        "attendance_session",
        *tenant_cols(),
        sa.Column("year_id", U, sa.ForeignKey("academic_year.id"), nullable=False, index=True),
        sa.Column("section_id", U, sa.ForeignKey("section.id"), nullable=False),
        sa.Column("on_date", sa.Date(), nullable=False),
        sa.Column("period", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("subject_id", U, sa.ForeignKey("subject.id")),
        sa.Column("taken_by", U),
        sa.Column("taken_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *stamps(),
        sa.UniqueConstraint("section_id", "on_date", "period"),
        sa.CheckConstraint("period BETWEEN 0 AND 16", name="period_range"),
    )
    op.create_index(
        "ix_attendance_session_changed", "attendance_session", ["school_id", "updated_at"]
    )
    op.create_table(
        "attendance_mark",
        *tenant_cols(),
        sa.Column(
            "session_id",
            U,
            sa.ForeignKey("attendance_session.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("mark", sa.String(2), nullable=False),
        sa.Column("note", sa.String(200)),
        sa.Column("source", sa.String(8), nullable=False, server_default="teacher"),
        *stamps(),
        sa.UniqueConstraint("session_id", "student_id"),
        sa.CheckConstraint("mark IN ('P','A','L','H','LV','OD')", name="mark_kind"),
    )
    op.create_table(
        "absence_event",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False),
        sa.Column("on_date", sa.Date(), nullable=False),
        *stamps(),
        sa.UniqueConstraint("student_id", "on_date"),
    )
    op.create_table(
        "leave_request",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), index=True),
        sa.Column("staff_id", U, sa.ForeignKey("staff_profile.id"), index=True),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("to_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("document_id", U, sa.ForeignKey("person_document.id")),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("decided_by", U),
        sa.Column("decided_at", TS),
        sa.Column("decision_note", sa.String(300)),
        *stamps(),
        sa.CheckConstraint("(student_id IS NULL) <> (staff_id IS NULL)", name="one_person"),
        sa.CheckConstraint("to_date >= from_date", name="dates_order"),
    )
    op.create_table(
        "staff_day",
        *tenant_cols(),
        sa.Column("staff_id", U, sa.ForeignKey("staff_profile.id"), nullable=False),
        sa.Column("on_date", sa.Date(), nullable=False),
        sa.Column("first_in", TS),
        sa.Column("last_out", TS),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("note", sa.String(200)),
        *stamps(),
        sa.UniqueConstraint("staff_id", "on_date"),
    )
    op.create_table(
        "attendance_device",
        *tenant_cols(),
        sa.Column("serial", sa.String(40), nullable=False, unique=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("allowed_ip", sa.String(45)),
        sa.Column("marks_students", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_seen", TS),
        sa.Column("last_stamp", sa.String(20)),
        *stamps(),
    )
    # A machine names only its serial number, so this one row per machine says which
    # organisation it belongs to. It holds nothing else and has no tenant policy.
    op.create_table(
        "device_route",
        sa.Column("serial", sa.String(40), primary_key=True),
        sa.Column("org_id", U, nullable=False),
    )
    op.create_table(
        "device_user",
        *tenant_cols(),
        sa.Column("pin", sa.String(20), nullable=False),
        sa.Column("staff_id", U, sa.ForeignKey("staff_profile.id")),
        sa.Column("student_id", U, sa.ForeignKey("student.id")),
        *stamps(),
        sa.UniqueConstraint("school_id", "pin"),
        sa.CheckConstraint("(student_id IS NULL) <> (staff_id IS NULL)", name="one_person"),
    )
    op.create_table(
        "device_punch",
        *tenant_cols(),
        sa.Column("device_id", U, sa.ForeignKey("attendance_device.id"), nullable=False),
        sa.Column("pin", sa.String(20), nullable=False),
        sa.Column("punched_at", TS, nullable=False),
        sa.Column("state", sa.String(4)),
        sa.Column("verify", sa.String(4)),
        sa.Column("raw", sa.String(200), nullable=False),
        sa.Column("staff_id", U),
        sa.Column("student_id", U),
        *stamps(),
        sa.UniqueConstraint("device_id", "pin", "punched_at"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
    for t in (
        "device_punch",
        "device_user",
        "device_route",
        "attendance_device",
        "staff_day",
        "leave_request",
        "absence_event",
        "attendance_mark",
        "attendance_session",
    ):
        op.drop_table(t)
