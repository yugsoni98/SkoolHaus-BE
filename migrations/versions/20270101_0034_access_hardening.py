"""access hardening: operator roles, read-only support sessions by default, and when an
invite was accepted (so a fresh account can set up its authenticator without another code)

Revision ID: 0034
Revises: 0033
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # support: read-only support sessions; admin: may also ask for write access.
    op.add_column(
        "platform_operator",
        sa.Column("role", sa.String(16), nullable=False, server_default="support"),
    )
    op.add_column(
        "session",
        sa.Column("support_write", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("user_account", sa.Column("invite_accepted_at", TS))


def downgrade() -> None:
    op.drop_column("user_account", "invite_accepted_at")
    op.drop_column("session", "support_write")
    op.drop_column("platform_operator", "role")
