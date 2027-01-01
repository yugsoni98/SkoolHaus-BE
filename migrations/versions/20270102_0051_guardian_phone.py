"""each guardian phone number in a table of its own, kept by a trigger, so a number is
found through an index: the JSON list can't use its index under row-level security,
which made big imports slow on a server holding many schools

Revision ID: 0051
Revises: 0050
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guardian_phone",
        sa.Column("org_id", U, nullable=False),
        sa.Column(
            "guardian_id",
            U,
            sa.ForeignKey(
                "guardian.id", ondelete="CASCADE", name="fk_guardian_phone_guardian_id_guardian"
            ),
            nullable=False,
        ),
        sa.Column("phone", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("guardian_id", "phone", name="pk_guardian_phone"),
    )
    op.create_index("ix_guardian_phone_org_id", "guardian_phone", ["org_id"])
    op.create_index("ix_guardian_phone_phone", "guardian_phone", ["phone"])
    enable_tenant_rls("guardian_phone")
    op.execute("""
        CREATE FUNCTION guardian_phone_sync() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM guardian_phone WHERE guardian_id = NEW.id;
            INSERT INTO guardian_phone (org_id, guardian_id, phone)
            SELECT DISTINCT NEW.org_id, NEW.id, p
            FROM jsonb_array_elements_text(COALESCE(NEW.phones, '[]'::jsonb)) AS p
            WHERE p <> '';
            RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER guardian_phone_sync
        AFTER INSERT OR UPDATE OF phones ON guardian
        FOR EACH ROW EXECUTE FUNCTION guardian_phone_sync()
    """)
    # Every organisation's numbers are copied, so forced row-level security is lifted.
    op.execute("ALTER TABLE guardian_phone NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE guardian NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        INSERT INTO guardian_phone (org_id, guardian_id, phone)
        SELECT DISTINCT g.org_id, g.id, p
        FROM guardian g, jsonb_array_elements_text(COALESCE(g.phones, '[]'::jsonb)) AS p
        WHERE p <> ''
    """)
    op.execute("ALTER TABLE guardian FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE guardian_phone FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS guardian_phone_sync ON guardian")
    op.execute("DROP FUNCTION IF EXISTS guardian_phone_sync()")
    disable_tenant_rls("guardian_phone")
    op.drop_table("guardian_phone")
