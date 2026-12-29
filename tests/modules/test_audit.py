import asyncio
import json
import uuid

import psycopg
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.audit.verify import add_partitions, verify_all, verify_org
from app.modules.audit.writer import MASK, audit, mask
from tests.access_helpers import make_member, make_org_setup
from tests.factories import make_org
from tests.identity_helpers import PASSWORD, bearer, make_staff, token_for

MOBILE = {"X-SkoolHaus-Client": "mobile"}


async def _rows(org_id: uuid.UUID) -> list[dict[str, object]]:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        res = await db.execute(text("SELECT * FROM audit_event ORDER BY seq"))
        return [dict(r) for r in res.mappings()]


def _owner_sql(sql: str, params: dict[str, object]) -> None:
    url = get_settings().database_migration_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url) as conn:
        conn.execute("SELECT set_config('app.org_id', %(org)s, true)", params)
        conn.execute("SELECT set_config('app.audit_maintenance', 'on', true)")
        conn.execute(sql, params)


async def _new_org() -> uuid.UUID:
    async with unit_of_work() as db:
        return await make_org(db)


def test_mask_hides_secrets() -> None:
    out = mask(
        {"name": "x", "new_password": "p", "nested": [{"otp_code": 1}], "phone": "9"},
        frozenset({"phone"}),
    )
    assert out == {"name": "x", "new_password": MASK, "nested": [{"otp_code": MASK}], "phone": MASK}


async def test_parallel_writes_keep_one_strict_chain() -> None:
    org = await _new_org()

    async def write(i: int) -> None:
        async with unit_of_work() as db:
            await audit(db, "test.parallel", org_id=org, changes={"i": i, "note": "ü"})

    await asyncio.gather(*(write(i) for i in range(25)))
    rows = await _rows(org)
    assert [r["seq"] for r in rows] == list(range(1, 26))
    async with unit_of_work() as db:
        report = await verify_org(db, org)
    assert report.ok
    assert report.rows == 25


async def test_app_role_cannot_change_or_delete_rows() -> None:
    org = await _new_org()
    async with unit_of_work() as db:
        await audit(db, "test.immutable", org_id=org)
    for sql in (
        "UPDATE audit_event SET action = 'x'",
        "DELETE FROM audit_event",
        "UPDATE audit_event_default SET action = 'x'",
        "SELECT * FROM audit_event_default",
        "SELECT * FROM security_log",
    ):
        with pytest.raises(DBAPIError):  # noqa: PT012
            async with unit_of_work() as db:
                await apply_tenant(db, org)
                await db.execute(text(sql))


async def test_owner_without_maintenance_flag_is_refused() -> None:
    org = await _new_org()
    async with unit_of_work() as db:
        await audit(db, "test.trigger", org_id=org)
    url = get_settings().database_migration_url.replace("postgresql+psycopg://", "postgresql://")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(url) as conn:  # noqa: PT012
        conn.execute("SELECT set_config('app.org_id', %s, true)", (str(org),))
        conn.execute("DELETE FROM audit_event")


async def test_tampering_breaks_verification_at_that_row() -> None:
    org = await _new_org()
    for i in range(5):
        async with unit_of_work() as db:
            await audit(db, "test.tamper", org_id=org, changes={"i": i})
    _owner_sql(
        "UPDATE audit_event SET changes = '{\"i\": 99}'::jsonb WHERE org_id = %(org)s AND seq = 3",
        {"org": str(org)},
    )
    async with unit_of_work() as db:
        report = await verify_org(db, org)
    assert (report.broken_at_seq, report.reason) == (3, "row was changed")
    _owner_sql("DELETE FROM audit_event WHERE org_id = %(org)s AND seq = 3", {"org": str(org)})
    async with unit_of_work() as db:
        report = await verify_org(db, org)
    assert (report.broken_at_seq, report.reason) == (3, "row missing")
    broken = [r for r in await verify_all() if not r.ok]
    assert org in {r.org_id for r in broken}


async def test_partitions_are_made_ahead() -> None:
    names = await add_partitions()
    assert len(names) == 3
    assert all(n.startswith("audit_event_") for n in names)
    assert await add_partitions() == names  # running again changes nothing


async def test_sign_in_is_audited_and_never_logs_secrets(
    client: AsyncClient, capsys: pytest.CaptureFixture[str]
) -> None:
    s = await make_staff()
    r = await client.post(
        "/api/v1/auth/login/password",
        headers=MOBILE,
        json={"identifier": s.phone, "password": PASSWORD},
    )
    assert r.status_code == 200, r.text
    tokens = r.json()
    await client.post(
        "/api/v1/auth/login/password",
        headers=MOBILE,
        json={"identifier": s.phone, "password": "wrong-password-123"},
    )
    auth = {"Authorization": f"Bearer {tokens['access_token']}"}
    await client.post("/api/v1/auth/logout-all", headers=auth)
    actions = [r["action"] for r in await _rows(s.org_id)]
    assert "auth.signed_in" in actions
    assert "auth.sign_in_failed" in actions  # kept although that request failed
    assert "auth.signed_out_everywhere" in actions
    dumped = json.dumps(await _rows(s.org_id), default=str)
    out = capsys.readouterr()
    for secret in (PASSWORD, "wrong-password-123", tokens["access_token"], tokens["refresh_token"]):
        assert secret not in dumped
        assert secret not in out.out + out.err


async def test_unknown_identifier_goes_to_security_log(client: AsyncClient) -> None:
    phone = "9000000123"
    await client.post(
        "/api/v1/auth/login/password",
        headers=MOBILE,
        json={"identifier": phone, "password": "whatever-it-is-1"},
    )
    url = get_settings().database_migration_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url) as conn:
        row = conn.execute(
            "SELECT kind, subject_hash, detail FROM security_log ORDER BY occurred_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    assert row[0] == "sign_in_failed"
    assert phone not in json.dumps(row, default=str)


async def test_role_changes_are_audited_and_readable_by_admins(client: AsyncClient) -> None:
    setup = await make_org_setup()
    admin_id = await make_member(setup, "school_admin")
    admin = bearer(await token_for(setup.org_id, admin_id))
    made = await client.post(
        "/api/v1/access/roles",
        headers=admin,
        json={"name": {"en": "Helper"}, "codes": ["identity.account.read"]},
    )
    role_id = made.json()["id"]
    page = await client.get(
        "/api/v1/audit/events", headers=admin, params={"action": "access.role.created"}
    )
    assert page.status_code == 200, page.text
    items = page.json()["items"]
    assert [i["target_id"] for i in items] == [role_id]
    assert items[0]["actor_account_id"] == str(admin_id)
    assert items[0]["changes"]["codes"] == ["identity.account.read"]
    reads = await client.get(
        "/api/v1/audit/events", headers=admin, params={"action": "audit.events.read"}
    )
    assert len(reads.json()["items"]) >= 1  # reading the log is itself logged

    first = await client.get("/api/v1/audit/events", headers=admin, params={"limit": 2})
    second = await client.get(
        "/api/v1/audit/events",
        headers=admin,
        params={"limit": 2, "cursor": first.json()["next_cursor"]},
    )
    assert first.json()["items"][-1]["seq"] > second.json()["items"][0]["seq"]

    teacher = bearer(await token_for(setup.org_id, await make_member(setup, "class_teacher")))
    assert (await client.get("/api/v1/audit/events", headers=teacher)).status_code == 403

    other = await make_org_setup()
    other_admin = bearer(await token_for(other.org_id, await make_member(other, "school_admin")))
    theirs = await client.get(
        "/api/v1/audit/events", headers=other_admin, params={"target_id": role_id}
    )
    assert theirs.json()["items"] == []
    async with unit_of_work() as db:
        report = await verify_org(db, setup.org_id)
    assert report.ok


async def test_sensitive_reads_are_audited() -> None:
    from typing import Annotated

    from pydantic import BaseModel

    from app.core.db.tenant import TenantContext, tenant_scope
    from app.core.http.sensitive import Sensitive
    from app.modules.audit.writer import redact_for

    class Out(BaseModel):
        name: str
        allergy: Annotated[str | None, Sensitive("health", "people.student.read_health")]

    org = await _new_org()
    target = uuid.uuid4()
    with tenant_scope(TenantContext(org_id=org)):
        async with unit_of_work() as db:
            await apply_tenant(db, org)
            shown = await redact_for(
                db, Out(name="A", allergy="nuts"), lambda c: True, "student", target
            )
            hidden = await redact_for(
                db, Out(name="A", allergy="nuts"), lambda c: True, "student", target, supported=True
            )
    assert shown["allergy"] == "nuts"
    assert "allergy" not in hidden
    rows = await _rows(org)
    assert [(r["action"], r["changes"]) for r in rows] == [
        ("sensitive.read.health", {"field": "allergy"})
    ]
