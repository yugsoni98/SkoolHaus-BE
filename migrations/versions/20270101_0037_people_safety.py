"""people and admissions: one student per application

Revision ID: 0037
Revises: 0033
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # An application is admitted once: it can point at one student only.
    op.create_index(
        "uq_application_student",
        "application",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("student_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_application_student", table_name="application")
