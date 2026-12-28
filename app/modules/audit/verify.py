"""Recomputing each organisation's chain to find the first broken link."""

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.engine import get_sessionmaker
from app.core.db.tenant import apply_tenant
from app.core.logging import get_logger
from app.modules.audit.writer import GENESIS, row_hash

log = get_logger("audit")


@dataclass(frozen=True)
class ChainReport:
    org_id: uuid.UUID
    rows: int
    broken_at_seq: int | None
    reason: str | None

    @property
    def ok(self) -> bool:
        return self.broken_at_seq is None


async def verify_org(db: AsyncSession, org_id: uuid.UUID, batch: int = 5000) -> ChainReport:
    await apply_tenant(db, org_id)
    expected_seq, prev, count, after = 1, GENESIS, 0, 0
    while True:
        rows = (
            (
                await db.execute(
                    text(
                        "SELECT * FROM audit_event WHERE org_id = :o AND seq > :after "
                        "ORDER BY seq LIMIT :n"
                    ),
                    {"o": org_id, "after": after, "n": batch},
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            return ChainReport(org_id, count, None, None)
        for r in rows:
            count += 1
            if r["seq"] != expected_seq:
                return ChainReport(org_id, count, expected_seq, "row missing")
            if r["prev_hash"] != prev:
                return ChainReport(org_id, count, r["seq"], "link to previous row broken")
            if row_hash(dict(r)) != r["hash"]:
                return ChainReport(org_id, count, r["seq"], "row was changed")
            prev, expected_seq, after = r["hash"], expected_seq + 1, r["seq"]


async def org_ids(db: AsyncSession) -> list[uuid.UUID]:
    # tenant_route is the platform's list of every organisation; it holds no school data.
    return list(
        (await db.execute(text("SELECT org_id FROM tenant_route ORDER BY org_id"))).scalars()
    )


def _maker(sm: async_sessionmaker[AsyncSession] | None) -> async_sessionmaker[AsyncSession]:
    return sm or get_sessionmaker()


async def verify_all(sm: async_sessionmaker[AsyncSession] | None = None) -> list[ChainReport]:
    async with _maker(sm)() as db, db.begin():
        ids = await org_ids(db)
    reports = []
    for org in ids:
        async with _maker(sm)() as db, db.begin():
            report = await verify_org(db, org)
        if not report.ok:
            log.error(
                "audit_chain_broken",
                org_id=str(org),
                seq=report.broken_at_seq,
                reason=report.reason,
            )
        reports.append(report)
    return reports


async def add_partitions(
    sm: async_sessionmaker[AsyncSession] | None = None, months_ahead: int = 2
) -> list[str]:
    async with _maker(sm)() as db, db.begin():
        names = []
        for i in range(months_ahead + 1):
            names.append(
                (
                    await db.execute(
                        text(
                            "SELECT audit_add_month((date_trunc('month', now()) "
                            "+ make_interval(months => :i))::date)"
                        ),
                        {"i": i},
                    )
                ).scalar_one()
            )
    return names
