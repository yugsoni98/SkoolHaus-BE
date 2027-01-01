"""room for the Excel content type on stored files, so a background export can keep an
.xlsx for its download

Revision ID: 0046
Revises: 0045
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A type change only: no row is updated, so forced row-level security stays as it is.
    op.alter_column(
        "file_object",
        "content_type",
        existing_type=sa.String(40),
        type_=sa.String(100),
        existing_nullable=False,
    )


def downgrade() -> None:
    # A stored Excel file's type is cut to fit; the file itself is untouched.
    op.alter_column(
        "file_object",
        "content_type",
        existing_type=sa.String(100),
        type_=sa.String(40),
        existing_nullable=False,
        postgresql_using="left(content_type, 40)",
    )
