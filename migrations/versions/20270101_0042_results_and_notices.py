"""results and notices: the day an exam plan ends, the sections its results are published
for, and the channels a notice goes by

Revision ID: 0042
Revises: 0040
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0042"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The last day the plan's exams cover. Results and report-card attendance are worked
    # out for the pupils in each section on that day, and attendance counts to it.
    op.add_column("assessment_plan", sa.Column("ends_on", sa.Date))
    # Sections whose results families can see; all of the class's sections once fully
    # published. Filled in for plans already published.
    op.add_column(
        "assessment_plan",
        sa.Column(
            "published_sections", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
    )
    op.execute(
        """
        UPDATE assessment_plan p SET published_sections = COALESCE((
            SELECT jsonb_agg(DISTINCT r.section_id::text) FROM exam_result r
            WHERE r.plan_id = p.id AND r.published), '[]'::jsonb)
        WHERE p.published_at IS NOT NULL
        """
    )
    # App push by default; SMS and WhatsApp only when the school picks them for a notice.
    op.add_column(
        "notice",
        sa.Column("channels", JSONB, nullable=False, server_default=sa.text("'[\"push\"]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("notice", "channels")
    op.drop_column("assessment_plan", "published_sections")
    op.drop_column("assessment_plan", "ends_on")
