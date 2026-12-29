import uuid

import pyotp
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.identity import totp
from app.modules.platform_ops import service
from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, token_for

OP_PASSWORD = "support-desk-phrase-77"
REASON = "Parent reports the fee receipt page is blank on Android"


async def _operator(email: str | None = None) -> tuple[str, str]:
    email = email or f"op-{uuid.uuid4().hex[:8]}@skoolhaus.example"
    async with unit_of_work() as db:
        _, secret = await service.create_operator(db, email, "Support", OP_PASSWORD)
    return email, secret


def _code(secret: str, step: int = 0) -> str:
    t = pyotp.TOTP(secret)
    return t.at(t.timecode(__import__("datetime").datetime.now()) * 30 + step * 30)


async def _login(client: AsyncClient, email: str, secret: str, step: int = 0) -> str:
    r = await client.post(
        "/api/v1/platform-ops/auth/login",
        json={"email": email, "password": OP_PASSWORD, "code": _code(secret, step)},
    )
    assert r.status_code == 200, r.text
    return str(r.json()["access_token"])


async def test_operator_sign_in_needs_password_and_code(client: AsyncClient) -> None:
    email, secret = await _operator()
    bad = await client.post(
        "/api/v1/platform-ops/auth/login",
        json={"email": email, "password": OP_PASSWORD, "code": "000000"},
    )
    assert bad.status_code == 401
    token = await _login(client, email, secret)
    # A code works once.
    again = await client.post(
        "/api/v1/platform-ops/auth/login",
        json={"email": email, "password": OP_PASSWORD, "code": _code(secret)},
    )
    assert again.status_code == 401
    # Operator tokens open no school route, and school tokens open no operator route.
    assert (await client.get("/api/v1/me", headers=bearer(token))).status_code == 401
    setup = await make_org_setup()
    school = bearer(await token_for(setup.org_id, await make_member(setup, "school_admin")))
    r = await client.post("/api/v1/platform-ops/impersonations", headers=school, json={})
    assert r.status_code == 401


async def test_impersonation_is_time_boxed_limited_and_audited(client: AsyncClient) -> None:
    email, secret = await _operator()
    op = bearer(await _login(client, email, secret))
    setup = await make_org_setup()
    admin_id = await make_member(setup, "school_admin")
    body = {
        "org_id": str(setup.org_id),
        "account_id": str(admin_id),
        "minutes": 15,
        "reason": "too short",
    }
    assert (
        await client.post("/api/v1/platform-ops/impersonations", headers=op, json=body)
    ).status_code == 422
    body["reason"] = REASON
    r = await client.post("/api/v1/platform-ops/impersonations", headers=op, json=body)
    assert r.status_code == 201, r.text
    out = r.json()
    assert "refresh_token" not in out
    h = bearer(out["access_token"])
    me = await client.get("/api/v1/me", headers=h)
    assert me.json()["supported_by"] is not None

    # No password, MFA, role or account changes while supporting.
    assert (
        await client.post(
            "/api/v1/me/password", headers=h, json={"current_password": "x", "new_password": "y"}
        )
    ).status_code == 403
    r = await client.post(
        "/api/v1/access/roles", headers=h, json={"name": {"en": "X"}, "codes": []}
    )
    assert r.json()["error"]["code"] == "auth.not_during_support"
    r = await client.patch(
        "/api/v1/platform/organisation", headers=h, json={"allow_support_access": True}
    )
    assert r.status_code == 403

    # What the operator does shows in the school's own log, marked as support.
    events = await client.get("/api/v1/audit/events", headers=h)
    assert events.status_code == 200
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        rows = (
            await db.execute(text("SELECT action, impersonated_by FROM audit_event ORDER BY seq"))
        ).all()
    actions = [a for a, _ in rows]
    assert "support.impersonation.started" in actions
    assert all(imp is not None for a, imp in rows if a == "audit.events.read")

    ended = await client.delete(
        f"/api/v1/platform-ops/impersonations/{out['session_id']}",
        headers=op,
        params={"org_id": str(setup.org_id)},
    )
    assert ended.status_code == 200
    assert (await client.get("/api/v1/me", headers=h)).status_code == 401


async def test_owner_can_switch_support_off_with_break_glass(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    admin = bearer(await token_for(setup.org_id, await make_member(setup, "school_admin")))
    assert (
        await client.patch(
            "/api/v1/platform/organisation", headers=admin, json={"allow_support_access": False}
        )
    ).status_code == 403
    r = await client.patch(
        "/api/v1/platform/organisation", headers=owner, json={"allow_support_access": False}
    )
    assert r.json() == {"allow_support_access": False}

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(
            text("UPDATE user_account SET status = 'active' WHERE id = :i"), {"i": setup.owner_id}
        )
    email, secret = await _operator()
    email2, secret2 = await _operator()
    op = bearer(await _login(client, email, secret))
    body = {
        "org_id": str(setup.org_id),
        "account_id": str(setup.owner_id),
        "minutes": 30,
        "reason": REASON,
    }
    r = await client.post("/api/v1/platform-ops/impersonations", headers=op, json=body)
    assert r.json()["error"]["code"] == "ops.support_access_off"
    r = await client.post(
        "/api/v1/platform-ops/impersonations",
        headers=op,
        json={**body, "second_operator_email": email, "second_operator_code": _code(secret, 1)},
    )
    assert r.json()["error"]["code"] == "ops.second_operator_invalid"  # can't approve yourself
    r = await client.post(
        "/api/v1/platform-ops/impersonations",
        headers=op,
        json={**body, "second_operator_email": email2, "second_operator_code": _code(secret2)},
    )
    assert r.status_code == 201, r.text


def test_ip_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "platform_ops_ip_allowlist", ["203.0.113.0/24"])
    assert service.ip_allowed("203.0.113.9")
    assert not service.ip_allowed("198.51.100.1")
    assert not service.ip_allowed(None)


def test_operator_secret_is_stored_encrypted() -> None:
    secret = totp.new_secret()
    assert secret not in totp.encrypt_secret(secret)
