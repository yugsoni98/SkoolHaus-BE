"""a phone's notification token is unique within an organisation, not across all of them:
a parent or teacher in two trusts on one phone registers it once in each

Revision ID: 0050
Revises: 0049
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # No rows change, so forced row-level security needs no lifting here.
    op.drop_constraint("uq_push_device_token_hash", "push_device", type_="unique")
    op.create_unique_constraint(
        "uq_push_device_org_id_token_hash", "push_device", ["org_id", "token_hash"]
    )


def downgrade() -> None:
    # One row per token again: keep the most recently seen. Rows of every organisation are
    # touched, so forced row-level security is lifted for the statement.
    op.execute("ALTER TABLE push_device NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DELETE FROM push_device p USING push_device q
        WHERE p.token_hash = q.token_hash AND (p.last_seen, p.id) < (q.last_seen, q.id)
    """)
    op.execute("ALTER TABLE push_device FORCE ROW LEVEL SECURITY")
    op.drop_constraint("uq_push_device_org_id_token_hash", "push_device", type_="unique")
    op.create_unique_constraint("uq_push_device_token_hash", "push_device", ["token_hash"])
