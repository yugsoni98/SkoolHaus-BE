"""Jobs that failed for good raise an alert, and the SkoolHaus team can retry or dismiss
them; each retry and dismissal is in the team's log and in the organisation's audit log."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.events import outbox
from app.core.events.handlers import handlers_for, on
from app.core.events.models import OutboxEvent
from tests.identity_helpers import bearer, token_for
from tests.modules.test_platform_console import OPS, _ops

DOWN = {"now": True}
RAN: list[str] = []


@on("test.failed_job")
async def flaky(session: AsyncSession, payload: dict[str, Any]) -> None:
    if DOWN["now"]:
        raise RuntimeError("gateway down for +919876543210")
    RAN.append(payload["n"])


async def _sessions() -> tuple[Any, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _dead_letter(org_id: uuid.UUID, n: str) -> uuid.UUID:
    """An event whose handler failed every retry, as the worker records it."""
    engine, sessions = await _sessions()
    try:
        async with sessions() as s, s.begin():
            ev = await outbox.emit(s, "test.failed_job", {"n": n}, org_id=org_id)
            event_id = ev.id
        (spec,) = handlers_for("test.failed_job")
        with pytest.raises(RuntimeError):
            await outbox.process_event(sessions, spec.name, event_id)
        await outbox.record_dead_letter(sessions, spec.name, event_id, "RuntimeError: down")
    finally:
        await engine.dispose()
    return event_id


async def test_a_dead_letter_raises_an_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.access_helpers import make_org_setup

    alerts: list[tuple[str, dict[str, str]]] = []
    logged: list[tuple[str, dict[str, Any]]] = []

    class Log:
        def error(self, event: str, **kw: Any) -> None:
            logged.append((event, kw))

    monkeypatch.setattr(outbox, "report_error", lambda msg, **tags: alerts.append((msg, tags)))
    monkeypatch.setattr(outbox, "log", Log())
    setup = await make_org_setup()
    await _dead_letter(setup.org_id, "alert")
    assert logged[0][0] == "dead_letter"
    assert logged[0][1]["org_id"] == str(setup.org_id)
    assert alerts == [
        ("A background job failed for good", {"task": handlers_for("test.failed_job")[0].name})
    ]


async def test_team_lists_retries_and_dismisses_failed_jobs(client: AsyncClient) -> None:
    from tests.access_helpers import make_org_setup

    setup = await make_org_setup()
    DOWN["now"] = True
    first = await _dead_letter(setup.org_id, "first")
    await _dead_letter(setup.org_id, "second")
    ops = await _ops(client)

    # School accounts never see this list.
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    assert (await client.get(f"{OPS}/failed-jobs", headers=owner)).status_code == 401

    listed = (await client.get(f"{OPS}/failed-jobs", headers=ops)).json()
    mine = [i for i in listed["items"] if i["org_id"] == str(setup.org_id)]
    assert len(mine) == 2
    assert listed["open"] >= 2
    one = next(i for i in mine if i["event_id"] == str(first))
    two = next(i for i in mine if i["event_id"] != str(first))
    assert one["state"] == "open"
    assert one["can_retry"]
    assert one["event"] == "test.failed_job"

    # Retry: the event goes back in the queue and the handler runs again.
    r = await client.post(f"{OPS}/failed-jobs/{one['id']}/retry", headers=ops, json={})
    assert r.status_code == 200, r.text
    again = await client.post(f"{OPS}/failed-jobs/{one['id']}/retry", headers=ops, json={})
    assert again.json()["error"]["code"] == "ops.failed_job_handled"
    async with unit_of_work() as db:
        ev = await db.get(OutboxEvent, first)
        assert ev is not None
        assert ev.status == "pending"
    DOWN["now"] = False
    engine, sessions = await _sessions()
    try:
        (spec,) = handlers_for("test.failed_job")
        assert await outbox.process_event(sessions, spec.name, first)
    finally:
        await engine.dispose()
    assert RAN[-1] == "first"

    # Dismiss needs a note.
    bad = await client.post(f"{OPS}/failed-jobs/{two['id']}/dismiss", headers=ops, json={})
    assert bad.status_code == 422
    r = await client.post(
        f"{OPS}/failed-jobs/{two['id']}/dismiss",
        headers=ops,
        json={"note": "School cancelled that notice"},
    )
    assert r.status_code == 200, r.text

    open_now = (await client.get(f"{OPS}/failed-jobs", headers=ops)).json()["items"]
    assert str(setup.org_id) not in [i["org_id"] for i in open_now]
    done = (await client.get(f"{OPS}/failed-jobs", headers=ops, params={"state": "all"})).json()
    states = {i["id"]: i for i in done["items"]}
    assert states[one["id"]]["state"] == "retried"
    assert states[two["id"]]["state"] == "dismissed"
    assert states[two["id"]]["note"] == "School cancelled that notice"
    assert states[two["id"]]["handled_by"]

    team = (
        await client.get(f"{OPS}/events", headers=ops, params={"org_id": str(setup.org_id)})
    ).json()
    actions = [e["action"] for e in team["items"]]
    assert "platform.failed_job.retried" in actions
    assert "platform.failed_job.dismissed" in actions
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        logged = set(
            (
                await db.execute(
                    text("SELECT action FROM audit_event WHERE actor_kind = 'operator'")
                )
            ).scalars()
        )
    assert {"platform.failed_job.retried", "platform.failed_job.dismissed"} <= logged


async def test_error_texts_are_masked_in_the_list(client: AsyncClient) -> None:
    from app.core.events.models import DeadLetter
    from tests.access_helpers import make_org_setup

    setup = await make_org_setup()
    async with unit_of_work() as db:
        db.add(
            DeadLetter(
                task="x:y", event_id=None, org_id=setup.org_id, error="no reply from 9876543210"
            )
        )
    ops = await _ops(client)
    items = (await client.get(f"{OPS}/failed-jobs", headers=ops)).json()["items"]
    row = next(i for i in items if i["org_id"] == str(setup.org_id))
    assert "9876543210" not in row["error"]
    assert row["can_retry"] is False
    r = await client.post(f"{OPS}/failed-jobs/{row['id']}/retry", headers=ops, json={})
    assert r.json()["error"]["code"] == "ops.failed_job_no_event"
    async with unit_of_work() as db:
        assert (
            await db.execute(select(DeadLetter).where(DeadLetter.id == uuid.UUID(row["id"])))
        ).scalar_one().replayed_at is None
