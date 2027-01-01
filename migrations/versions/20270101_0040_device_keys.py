"""punch machines need their own key or a pinned address; refused calls are kept for the school

Revision ID: 0040
Revises: 0039
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Only a hash of the key is kept. A machine with neither a key nor a pinned address is no
    # longer heard: the serial number alone is printed on the machine.
    op.add_column("attendance_device", sa.Column("key_hash", sa.String(64)))
    op.add_column("attendance_device", sa.Column("refused_at", sa.DateTime(timezone=True)))
    op.add_column("attendance_device", sa.Column("refused_ip", sa.String(45)))
    op.add_column(
        "attendance_device",
        sa.Column("refused_count", sa.Integer, nullable=False, server_default="0"),
    )


def downgrade() -> None:
    for col in ("refused_count", "refused_ip", "refused_at", "key_hash"):
        op.drop_column("attendance_device", col)
