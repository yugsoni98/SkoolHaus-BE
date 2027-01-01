"""a pupil who left can be admitted again through a later application

Revision ID: 0043
Revises: 0040
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # One application still admits one pupil, and a pupil is admitted once per admission
    # cycle; a pupil who left may come back through a later cycle's application.
    op.drop_index("uq_application_student", table_name="application")
    op.create_index(
        "uq_application_student",
        "application",
        ["cycle_id", "student_id"],
        unique=True,
        postgresql_where=sa.text("student_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_application_student", table_name="application")
    # The older rule allows one application per pupil: an earlier application of a pupil
    # who was admitted again keeps its history but no longer points at the pupil. Row-level
    # security is lifted for the owner only while every school's rows are updated.
    op.execute("ALTER TABLE application NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        UPDATE application a SET student_id = NULL
        WHERE student_id IS NOT NULL AND EXISTS (
            SELECT 1 FROM application b
            WHERE b.student_id = a.student_id
              AND (b.created_at, b.id) > (a.created_at, a.id)
        )
    """)
    op.execute("ALTER TABLE application FORCE ROW LEVEL SECURITY")
    op.create_index(
        "uq_application_student",
        "application",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("student_id IS NOT NULL"),
    )
