"""attendance and timetable rules: punches a wrong machine clock made are flagged, and a
bell schedule can have a shorter day (such as a Saturday half day)

Revision ID: 0044
Revises: 0043
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import J

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # "future" or "before_device": kept for the record, counted in no staff day
    op.add_column("device_punch", sa.Column("flag", sa.String(16)))
    # days (0 Monday to 6 Sunday) that run on the shorter list of periods
    op.add_column(
        "bell_schedule",
        sa.Column("half_days", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "bell_schedule",
        sa.Column("half_day_periods", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("bell_schedule", "half_day_periods")
    op.drop_column("bell_schedule", "half_days")
    op.drop_column("device_punch", "flag")
