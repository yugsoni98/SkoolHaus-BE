"""families' deletion requests done by the system, legal holds, proof for paper consent, and
consent records that can't be changed or deleted

Revision ID: 0045
Revises: 0040
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from migrations.columns import U

revision: str = "0045"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    # A legal hold stops any deletion of the pupil's data while it stands.
    op.add_column("student", sa.Column("legal_hold_reason", sa.String(300)))
    op.add_column("student", sa.Column("legal_hold_by", U))
    op.add_column("student", sa.Column("legal_hold_at", TS))
    op.add_column("student", sa.Column("erased_at", TS))
    op.add_column("guardian", sa.Column("erased_at", TS))

    # The deletion plan one person makes and a second approves.
    op.add_column("data_request", sa.Column("erasure_plan", JSONB))
    op.add_column("data_request", sa.Column("planned_by", U))
    op.add_column("data_request", sa.Column("planned_at", TS))

    # Paper consent needs a scan or a note of where the form is kept.
    op.add_column(
        "consent_record",
        sa.Column("proof_document_id", U, sa.ForeignKey("person_document.id")),
    )
    op.add_column("consent_record", sa.Column("paper_kept_at", sa.String(200)))

    # Consent history outlives the pupil's record: no cascade when a student row goes.
    op.drop_constraint("fk_consent_record_student_id_student", "consent_record", type_="foreignkey")
    op.create_foreign_key(
        "fk_consent_record_student_id_student",
        "consent_record",
        "student",
        ["student_id"],
        ["id"],
    )

    # Append-only in the database. The one change allowed is a deletion request's: the free
    # text and the scan are cleared, and everything else stays exactly as it was.
    op.execute("""
        CREATE FUNCTION consent_record_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            free text[] := ARRAY['note', 'paper_kept_at', 'proof_document_id',
                                 'updated_at', 'updated_by'];
        BEGIN
            IF TG_OP = 'UPDATE'
               AND (to_jsonb(NEW) - free) = (to_jsonb(OLD) - free)
               AND NEW.note IS NULL AND NEW.paper_kept_at IS NULL
               AND NEW.proof_document_id IS NULL THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'consent_record rows cannot be changed or deleted'
                USING ERRCODE = 'insufficient_privilege';
        END $$
    """)
    op.execute("""
        CREATE TRIGGER consent_record_no_change BEFORE UPDATE OR DELETE ON consent_record
        FOR EACH ROW EXECUTE FUNCTION consent_record_append_only()
    """)
    op.execute("""
        CREATE TRIGGER consent_record_no_truncate BEFORE TRUNCATE ON consent_record
        FOR EACH STATEMENT EXECUTE FUNCTION consent_record_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER consent_record_no_truncate ON consent_record")
    op.execute("DROP TRIGGER consent_record_no_change ON consent_record")
    op.execute("DROP FUNCTION consent_record_append_only()")
    op.drop_constraint("fk_consent_record_student_id_student", "consent_record", type_="foreignkey")
    op.create_foreign_key(
        "fk_consent_record_student_id_student",
        "consent_record",
        "student",
        ["student_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_column("consent_record", "paper_kept_at")
    op.drop_column("consent_record", "proof_document_id")
    for col in ("planned_at", "planned_by", "erasure_plan"):
        op.drop_column("data_request", col)
    op.drop_column("guardian", "erased_at")
    for col in ("erased_at", "legal_hold_at", "legal_hold_by", "legal_hold_reason"):
        op.drop_column("student", col)
