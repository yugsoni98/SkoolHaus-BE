"""Files made and read by background jobs are cleared away: a job's file after the school's
keeping time (7 days unless the school changes it), and what a crash left behind after a
day. A file still inside its keeping time stays, and another organisation's files are never
touched by this organisation's clean-up."""

import io
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.files import storage
from app.core.jobs import cleanup
from tests.jobs_helpers import actions, files_left, finish, started
from tests.people_helpers import P, school_year

PLATFORM = "/api/v1/platform/settings"


@pytest.fixture(autouse=True)
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))
    return tmp_path


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _export(client: AsyncClient, owner: dict[str, str], setup: Any, year: Any) -> Any:
    job = await started(
        await client.get(
            f"{P}/exports/students",
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
        ),
        "people.students.export",
    )
    done = await finish(client, setup.org_id, owner, job["id"])
    assert done["file_url"], done
    return done


async def _sql(org_id: uuid.UUID, sql: str, **params: Any) -> Any:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        result = await db.execute(text(sql), params)
        return result.all() if result.returns_rows else None


async def _age_job(org_id: uuid.UUID, job_id: str, days: float) -> None:
    await _sql(
        org_id,
        "UPDATE job SET finished_at = now() - make_interval(secs => :s), "
        "created_at = now() - make_interval(secs => :s) WHERE id = :j",
        s=days * 86400,
        j=job_id,
    )


async def _job_key(org_id: uuid.UUID, job_id: str) -> str:
    [(key,)] = await _sql(
        org_id,
        "SELECT f.storage_key FROM file_object f JOIN job j ON j.file_id = f.id WHERE j.id = :j",
        j=job_id,
    )
    return str(key)


def _age_file(root: Path, key: str, days: float) -> None:
    moment = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    os.utime(root / key, (moment, moment))


async def _school_days(client: AsyncClient, owner: dict[str, str], school: Any, days: Any) -> Any:
    return await client.put(
        PLATFORM,
        headers=owner,
        json={
            "module": "platform",
            "key": "job_file_days",
            "value": days,
            "school_id": str(school),
        },
    )


async def test_a_file_past_its_keeping_time_is_cleared_and_the_job_says_so(
    client: AsyncClient, app: FastAPI, sessions: async_sessionmaker[AsyncSession], root: Path
) -> None:
    setup, owner, year, _ = await school_year(client)
    old = await _export(client, owner, setup, year)
    fresh = await _export(client, owner, setup, year)
    old_key = await _job_key(setup.org_id, old["id"])
    fresh_key = await _job_key(setup.org_id, fresh["id"])
    # A job's file is kept in the organisation's job folder.
    assert old_key.startswith(f"{setup.org_id}/jobs/out/")
    await _age_job(setup.org_id, old["id"], 8)
    await _age_job(setup.org_id, fresh["id"], 6)

    done = await cleanup.sweep_org(sessions, app.state.registry, setup.org_id, datetime.now(UTC))
    assert done["expired"] == 1
    assert not (root / old_key).exists()
    assert (root / fresh_key).exists()
    assert (
        await _sql(setup.org_id, "SELECT 1 FROM file_object WHERE storage_key = :k", k=old_key)
        == []
    )

    gone = (await client.get(f"/api/v1/jobs/{old['id']}", headers=owner)).json()
    assert gone["status"] == "done"
    assert (gone["file_url"], gone["file_expired"]) == (None, True)
    assert gone["result"]["rows"] == old["result"]["rows"]
    kept = (await client.get(f"/api/v1/jobs/{fresh['id']}", headers=owner)).json()
    assert kept["file_url"]
    assert kept["file_expired"] is False
    assert (await client.get(kept["file_url"])).status_code == 200
    assert await actions(setup.org_id, "job.files_cleared") == ["job.files_cleared"]

    # Running it again finds nothing more to do.
    again = await cleanup.sweep_org(sessions, app.state.registry, setup.org_id, datetime.now(UTC))
    assert again == {"expired": 0, "abandoned": 0, "uploads": 0, "rows": 0, "orphans": 0}


async def test_a_school_keeps_files_longer_within_limits(
    client: AsyncClient, app: FastAPI, sessions: async_sessionmaker[AsyncSession], root: Path
) -> None:
    setup, owner, year, _ = await school_year(client)
    for bad in (0, 91):
        r = await _school_days(client, owner, setup.jaipur, bad)
        assert r.status_code == 422, r.text
    assert (await _school_days(client, owner, setup.jaipur, 30)).status_code == 200
    schema = (await client.get(f"{PLATFORM}/schema", headers=owner)).json()["modules"]
    [field] = next(m for m in schema if m["key"] == "platform")["fields"]
    assert (field["key"], field["default"], field["minimum"], field["maximum"]) == (
        "job_file_days",
        7,
        1,
        90,
    )
    assert field["unit"] == "days"

    job = await _export(client, owner, setup, year)
    key = await _job_key(setup.org_id, job["id"])
    await _age_job(setup.org_id, job["id"], 20)
    await cleanup.sweep_org(sessions, app.state.registry, setup.org_id, datetime.now(UTC))
    assert (root / key).exists()
    await _age_job(setup.org_id, job["id"], 31)
    await cleanup.sweep_org(sessions, app.state.registry, setup.org_id, datetime.now(UTC))
    assert not (root / key).exists()


async def test_another_organisations_files_are_untouched(
    client: AsyncClient, app: FastAPI, sessions: async_sessionmaker[AsyncSession], root: Path
) -> None:
    mine, my_owner, my_year, _ = await school_year(client)
    theirs, their_owner, their_year, _ = await school_year(client)
    a = await _export(client, my_owner, mine, my_year)
    b = await _export(client, their_owner, theirs, their_year)
    a_key, b_key = await _job_key(mine.org_id, a["id"]), await _job_key(theirs.org_id, b["id"])
    await _age_job(mine.org_id, a["id"], 10)
    await _age_job(theirs.org_id, b["id"], 10)
    # Their bytes left behind too, a week old, but not this organisation's.
    stray = f"{theirs.org_id}/jobs/out/{uuid.uuid4()}"
    await storage.backend().put(stray, b"x", "text/csv")
    _age_file(root, stray, 7)

    await cleanup.sweep_org(sessions, app.state.registry, mine.org_id, datetime.now(UTC))
    assert not (root / a_key).exists()
    assert (root / b_key).exists()
    assert (root / stray).exists()
    back = (await client.get(f"/api/v1/jobs/{b['id']}", headers=their_owner)).json()
    assert back["file_url"]
    assert not back["file_expired"]

    # The nightly run goes through every organisation, each under its own tenant.
    total = await cleanup.sweep(sessions, app.state.registry)
    assert total["expired"] >= 1
    assert not (root / b_key).exists()
    assert not (root / stray).exists()


async def test_what_a_crash_left_behind_goes_after_a_day(
    client: AsyncClient, app: FastAPI, sessions: async_sessionmaker[AsyncSession], root: Path
) -> None:
    setup, owner, year, _ = await school_year(client)
    sheet = (
        "admission_number,first_name,last_name,birth_date,gender,class,section\n"
        "OLD/1,Isha,Patel,12-03-2014,F,6,A\n"
    )
    # An import the worker never ran: its upload waits in storage.
    stuck = await started(
        await client.post(
            f"{P}/import",
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
            content=sheet,
        ),
        "people.students.import",
    )
    waiting = await started(
        await client.post(
            f"{P}/import",
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
            content=sheet,
        ),
        "people.students.import",
    )
    assert await files_left(setup.org_id) == 2
    [(upload_key,)] = await _sql(
        setup.org_id,
        "SELECT f.storage_key FROM file_object f JOIN job j "
        "ON (j.params->>'upload_file_id')::uuid = f.id WHERE j.id = :j",
        j=stuck["id"],
    )
    assert upload_key.startswith(f"{setup.org_id}/jobs/in/")
    await _age_job(setup.org_id, stuck["id"], 2)
    await _sql(
        setup.org_id,
        "UPDATE file_object SET created_at = now() - interval '2 days' WHERE storage_key = :k",
        k=upload_key,
    )
    # Bytes with no row: an export that failed after saving, a day and a half ago, and one
    # being written right now that must stay.
    old_orphan = f"{setup.org_id}/jobs/out/{uuid.uuid4()}"
    new_orphan = f"{setup.org_id}/jobs/out/{uuid.uuid4()}"
    dropped_upload = f"{setup.org_id}/jobs/in/{uuid.uuid4()}"
    for key in (old_orphan, new_orphan, dropped_upload):
        await storage.backend().put(key, b"x", "text/csv")
    _age_file(root, old_orphan, 1.5)
    _age_file(root, dropped_upload, 3)
    # A school's own (non-job) file is never looked at, however old.
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        own = await storage.save_generated(
            db, setup.org_id, setup.jaipur, b"%PDF-1", "tc.pdf", "application/pdf", None
        )
    _age_file(root, own.storage_key, 400)

    done = await cleanup.sweep_org(sessions, app.state.registry, setup.org_id, datetime.now(UTC))
    assert (done["abandoned"], done["uploads"], done["orphans"]) == (1, 1, 2)
    assert not (root / upload_key).exists()
    assert not (root / old_orphan).exists()
    assert not (root / dropped_upload).exists()
    assert (root / new_orphan).exists()
    assert (root / own.storage_key).exists()
    # The upload of the import still waiting to run is kept for it.
    assert await files_left(setup.org_id) == 1
    failed = (await client.get(f"/api/v1/jobs/{stuck['id']}", headers=owner)).json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "job.abandoned"
    fine = await finish(client, setup.org_id, owner, waiting["id"])
    assert fine["status"] == "done", fine
    assert await files_left(setup.org_id) == 0
    # The abandoned job's event, run late alongside, did nothing to it.
    late = (await client.get(f"/api/v1/jobs/{stuck['id']}", headers=owner)).json()
    assert late["status"] == "failed"


class _Pages:
    def __init__(self, objects: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.objects = objects

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        found = [
            {"Key": k, "LastModified": o["at"]}
            for (b, k), o in self.objects.items()
            if b == Bucket and k.startswith(Prefix)
        ]
        return [{"Contents": found[:1]}, {"Contents": found[1:]}, {}]


class _Bucket:
    def __init__(self, settings: Settings) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}

    def put_object(self, **kw: Any) -> dict[str, Any]:
        self.objects[(kw["Bucket"], kw["Key"])] = {**kw, "at": datetime.now(UTC)}
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)]["Body"])}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop((Bucket, Key), None)
        return {}

    def get_paginator(self, name: str) -> _Pages:
        assert name == "list_objects_v2"
        return _Pages(self.objects)


async def test_a_bucket_is_cleaned_the_same_way(
    client: AsyncClient,
    app: FastAPI,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[_Bucket] = []

    def factory(s: Settings) -> _Bucket:
        made.append(_Bucket(s))
        return made[-1]

    s = get_settings()
    monkeypatch.setattr(storage, "CLIENT_FACTORY", factory)
    monkeypatch.setattr(s, "files_backend", "s3")
    monkeypatch.setattr(s, "files_s3_bucket", "skoolhaus-files")
    monkeypatch.setattr(s, "files_s3_prefix", "prod/")
    storage.backend()
    setup, owner, year, _ = await school_year(client)
    old = await _export(client, owner, setup, year)
    fresh = await _export(client, owner, setup, year)
    old_key = await _job_key(setup.org_id, old["id"])
    fresh_key = await _job_key(setup.org_id, fresh["id"])
    await _age_job(setup.org_id, old["id"], 8)
    orphan = f"{setup.org_id}/jobs/out/{uuid.uuid4()}"
    await storage.backend().put(orphan, b"x", "text/csv")
    bucket = made[-1].objects
    bucket[("skoolhaus-files", f"prod/{orphan}")]["at"] = datetime.now(UTC) - timedelta(days=2)
    listed = dict(await storage.list_keys(f"{setup.org_id}/jobs/"))
    assert set(listed) == {old_key, fresh_key, orphan}

    done = await cleanup.sweep_org(sessions, app.state.registry, setup.org_id, datetime.now(UTC))
    assert (done["expired"], done["orphans"]) == (1, 1)
    assert set(k for _, k in bucket) == {f"prod/{fresh_key}"}


def test_the_clean_up_runs_every_night() -> None:
    from app.core.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule["jobs-clear-files"]
    assert entry["task"] == "core.clear_job_files"
    assert "core.clear_job_files" in celery_app.tasks
