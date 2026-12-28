"""Column sets that many migrations repeat."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

U = pg.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)
J = pg.JSONB()


def stamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", U, nullable=True),
        sa.Column("updated_by", U, nullable=True),
    ]


def tenant_cols(school: bool = True) -> list[sa.Column[object]]:
    cols = [
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, nullable=False, index=True),
    ]
    if school:
        cols.append(sa.Column("school_id", U, nullable=False, index=True))
    return cols


def empty_list() -> sa.TextClause:
    return sa.text("'[]'::jsonb")
