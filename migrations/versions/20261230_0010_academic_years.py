"""academic: academic_year and academic_term

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

U = pg.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)


def stamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", U, nullable=True),
        sa.Column("updated_by", U, nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "academic_year",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, nullable=False, index=True),
        sa.Column("school_id", U, sa.ForeignKey("school.id"), nullable=False, index=True),
        sa.Column("name", sa.String(20), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("board", sa.String(16), nullable=True),
        *stamps(),
        sa.UniqueConstraint("school_id", "name"),
        sa.CheckConstraint("end_date > start_date", name="dates"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_academic_year_one_active ON academic_year (school_id) "
        "WHERE status = 'active'"
    )
    # Years of one school never overlap, enforced by the database itself.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        "ALTER TABLE academic_year ADD CONSTRAINT ex_academic_year_overlap "
        "EXCLUDE USING gist (school_id WITH =, daterange(start_date, end_date, '[]') "
        "WITH &&)"
    )
    enable_tenant_rls("academic_year")

    op.create_table(
        "academic_term",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, nullable=False, index=True),
        sa.Column("school_id", U, nullable=False),
        sa.Column(
            "year_id",
            U,
            sa.ForeignKey("academic_year.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", pg.JSONB(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        *stamps(),
        sa.CheckConstraint("end_date >= start_date", name="dates"),
    )
    op.execute(
        "ALTER TABLE academic_term ADD CONSTRAINT ex_academic_term_overlap "
        "EXCLUDE USING gist (year_id WITH =, daterange(start_date, end_date, '[]') "
        "WITH &&)"
    )
    enable_tenant_rls("academic_term")


def downgrade() -> None:
    disable_tenant_rls("academic_term")
    op.drop_table("academic_term")
    disable_tenant_rls("academic_year")
    op.drop_table("academic_year")
