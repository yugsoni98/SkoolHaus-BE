import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.http.errors import NotAuthenticated
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.keys import jwks, key_ring
from app.modules.identity.models import AuthSession, UserAccount
from app.modules.identity.sessions import (
    ClientInfo,
    is_revoked,
    revoke_all_for_account,
    revoke_session,
    rotate,
    start_session,
)
from app.modules.identity.tokens import (
    decode_access_token,
    issue_access_token,
    org_from_refresh_token,
)
from tests.factories import make_org

CLIENT = ClientInfo(ip="203.0.113.7", device_label="Pixel 7", platform="android")


async def _active_account(kind: str = "guardian") -> UserAccount:
    async with unit_of_work() as db:
        org = await make_org(db)
        acct = await create_account(
            db, org, NewAccount("Kiran", kind, phone=f"98{uuid.uuid4().int % 10**8:08d}")
        )
        acct.status = "active"
    return acct


def test_access_token_round_trip_and_claims() -> None:
    org, acct, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = issue_access_token(
        account_id=acct, org_id=org, session_id=sid, kind="staff", perm_version=3
    )
    claims = decode_access_token(token)
    assert (claims.account_id, claims.org_id, claims.session_id, claims.perm_version) == (
        acct,
        org,
        sid,
        3,
    )
    payload = jwt.decode(token, options={"verify_signature": False})
    assert set(payload) == {"sub", "org", "sid", "kind", "pv", "iat", "exp", "iss", "aud"}
    assert jwt.get_unverified_header(token)["alg"] == "EdDSA"


def test_tampered_expired_and_foreign_tokens_are_refused() -> None:
    org, acct, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = issue_access_token(
        account_id=acct, org_id=org, session_id=sid, kind="staff", perm_version=1
    )
    head, body, sig = token.split(".")
    with pytest.raises(NotAuthenticated):
        decode_access_token(f"{head}.{body}x.{sig}")
    expired = issue_access_token(
        account_id=acct,
        org_id=org,
        session_id=sid,
        kind="staff",
        perm_version=1,
        expires_at=datetime.now(UTC) - timedelta(1),
    )
    with pytest.raises(NotAuthenticated) as e:
        decode_access_token(expired)
    assert e.value.code == "auth.token_expired"
    forged = jwt.encode(
        {"sub": str(acct)}, "secret", algorithm="HS256", headers={"kid": key_ring().kid}
    )
    with pytest.raises(NotAuthenticated):
        decode_access_token(forged)
    none_alg = jwt.encode({"sub": str(acct)}, None, algorithm="none")  # type: ignore[arg-type]
    with pytest.raises(NotAuthenticated):
        decode_access_token(none_alg)


def test_jwks_lists_current_key() -> None:
    keys = jwks()["keys"]
    assert keys[0]["kid"] == key_ring().kid
    assert keys[0]["crv"] == "Ed25519"
    assert "d" not in keys[0]


async def test_refresh_rotates_and_reuse_revokes_family() -> None:
    acct = await _active_account()
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        account = await db.get(UserAccount, acct.id)
        assert account is not None
        first = await start_session(db, account, CLIENT)
    assert first.refresh_token is not None
    assert org_from_refresh_token(first.refresh_token) == acct.org_id
    async with unit_of_work() as db:
        second = await rotate(db, first.refresh_token, CLIENT)
    assert second.refresh_token != first.refresh_token
    # Using the old token again is theft: the whole family is revoked, and that sticks.
    async with unit_of_work() as db:
        with pytest.raises(NotAuthenticated) as e:
            await rotate(db, first.refresh_token, CLIENT)
    assert e.value.code == "auth.refresh_reused"
    assert await is_revoked(first.session_id)
    async with unit_of_work() as db:
        with pytest.raises(NotAuthenticated):
            await rotate(db, second.refresh_token or "", CLIENT)
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        sess = (await db.execute(select(AuthSession))).scalar_one()
        assert sess.revoked_reason == "refresh_reuse"


async def test_logout_revokes_at_once_and_logout_all() -> None:
    acct = await _active_account("staff")
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        account = await db.get(UserAccount, acct.id)
        assert account is not None
        a = await start_session(db, account, CLIENT)
        b = await start_session(db, account, CLIENT)
        c = await start_session(db, account, CLIENT)
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        assert await revoke_session(db, a.session_id, "logout")
    assert await is_revoked(a.session_id)
    async with unit_of_work() as db:
        with pytest.raises(NotAuthenticated):
            await rotate(db, a.refresh_token or "", CLIENT)
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        assert (
            await revoke_all_for_account(db, acct.id, "logout_all", except_session=c.session_id)
            == 1
        )
    assert await is_revoked(b.session_id)
    assert not await is_revoked(c.session_id)


async def test_idle_expiry() -> None:
    acct = await _active_account()
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        account = await db.get(UserAccount, acct.id)
        assert account is not None
        t = await start_session(db, account, CLIENT)
        sess = await db.get(AuthSession, t.session_id)
        assert sess is not None
        sess.idle_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    async with unit_of_work() as db:
        with pytest.raises(NotAuthenticated):
            await rotate(db, t.refresh_token or "", CLIENT)


async def test_impersonation_session_has_no_refresh_and_ends_on_time() -> None:
    acct = await _active_account("staff")
    async with unit_of_work() as db:
        await apply_tenant(db, acct.org_id)
        account = await db.get(UserAccount, acct.id)
        assert account is not None
        t = await start_session(db, account, CLIENT, impersonated_by=uuid.uuid4(), minutes=20)
    assert t.refresh_token is None
    claims = decode_access_token(t.access_token)
    assert claims.impersonated_by is not None
