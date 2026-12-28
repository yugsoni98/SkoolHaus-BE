"""people: person_document, consent_record

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "person_document",
        *tenant_cols(),
        sa.Column("subject_type", sa.String(12), nullable=False),
        sa.Column("subject_id", U, nullable=False, index=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("file_id", U, sa.ForeignKey("file_object.id"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="received"),
        sa.Column("verified_by", U),
        sa.Column("verified_at", sa.Date()),
        sa.Column("note", sa.String(300)),
        *stamps(),
    )
    op.create_table(
        "consent_record",
        *tenant_cols(),
        sa.Column(
            "student_id",
            U,
            sa.ForeignKey("student.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("guardian_id", U, sa.ForeignKey("guardian.id")),
        sa.Column("purpose", sa.String(24), nullable=False),
        sa.Column("given", sa.Boolean(), nullable=False),
        sa.Column("method", sa.String(12), nullable=False),
        sa.Column("note", sa.String(300)),
        *stamps(),
    )
    for t in ("person_document", "consent_record"):
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in ("consent_record", "person_document"):
        disable_tenant_rls(t)
        op.drop_table(t)
