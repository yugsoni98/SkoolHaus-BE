"""Nightly fee jobs run one school at a time, so one school's error stops nobody else."""

import uuid
from datetime import date
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from tests.fees_helpers import F, fee_school, kid


async def test_one_schools_failure_does_not_stop_the_others(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.core.config import get_settings
    from app.modules.fees import invoices
    from app.modules.fees.jobs import run_each_school, run_for_school
    from app.modules.fees.models import Invoice

    late = {"grace_days": 0, "kind": "flat", "amount": 10_000, "cap": 10_000}
    schools = []
    for name in ("Asha", "Bela"):
        setup, owner, year, secs, _, _ = await fee_school(client, late=late)
        k = await kid(client, owner, setup, secs["Class 1 A"]["id"], name)
        r = await client.post(
            f"{F}/invoices/generate",
            headers=owner,
            params={"year_id": year["id"], "dry_run": "false"},
        )
        assert r.status_code == 200, r.text
        schools.append((setup, k))
    bad, good = schools[0][0], schools[1][0]
    real = invoices.apply_late_fees

    async def flaky(db: Any, school_id: uuid.UUID, today: date) -> int:
        changed = await real(db, school_id, today)  # writes, then fails: must roll back
        if school_id == bad.jaipur:
            raise RuntimeError("this school's data is broken")
        return changed

    async def fees() -> list[int]:
        out = []
        for setup, k in schools:
            async with unit_of_work() as db:
                await apply_tenant(db, setup.org_id)
                out.append(
                    (
                        await db.execute(
                            select(Invoice.late_fee).where(Invoice.student_id == uuid.UUID(k["id"]))
                        )
                    ).scalar_one()
                )
        return out

    monkeypatch.setattr(invoices, "apply_late_fees", flaky)
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        out = await run_each_school(sessions, "late_fees")
        assert str(bad.jaipur) in out["failed"]
        assert str(good.jaipur) not in out["failed"]
        assert await fees() == [0, 10_000]
        # once the school is mended, its own run catches up; nothing else is left behind
        monkeypatch.undo()
        assert await run_for_school(sessions, "late_fees", bad.org_id, bad.jaipur) == 1
        assert await fees() == [10_000, 10_000]
    finally:
        await engine.dispose()


def test_the_nightly_task_queues_one_task_per_school(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.workers import celery_app as worker

    sent: list[tuple[Any, ...]] = []
    pairs = [(uuid.uuid4(), uuid.uuid4()), (uuid.uuid4(), uuid.uuid4())]

    async def fake_schools(sessions: Any, job: str) -> list[tuple[uuid.UUID, uuid.UUID]]:
        assert job == "late_fees"
        return pairs

    monkeypatch.setattr("app.modules.fees.jobs.schools_for", fake_schools)
    monkeypatch.setattr(
        worker.fees_school_job,
        "apply_async",
        lambda args, queue: sent.append((*args[:3], queue)),
    )
    assert worker.fees_late_fees() == 2
    assert sent == [("late_fees", str(o), str(s), "finance") for o, s in pairs]
