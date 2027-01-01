"""Gapless numbers: one row per school, kind and year, locked while a number is taken. The
number belongs to the transaction, so a rollback gives it back."""

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.files.models import IdSequence


async def next_number(
    db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID, kind: str, year: int = 0
) -> int:
    await db.execute(
        insert(IdSequence)
        .values(id=uuid7(), org_id=org_id, school_id=school_id, kind=kind, year=year, next_value=1)
        .on_conflict_do_nothing(index_elements=["school_id", "kind", "year"])
    )
    row = (
        await db.execute(
            select(IdSequence)
            .where(
                IdSequence.school_id == school_id, IdSequence.kind == kind, IdSequence.year == year
            )
            .with_for_update()
        )
    ).scalar_one()
    value = row.next_value
    row.next_value = value + 1
    await db.flush()
    return value


def format_number(pattern: str, *, short: str, year: int | str, seq: int) -> str:
    """`{short}/{year}/{seq:04d}` style patterns; only these three names are allowed. The year
    may be printed as a financial year, like 2026-27."""
    return pattern.format(short=short, year=year, seq=seq)
