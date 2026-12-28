import pyotp
from httpx import AsyncClient

from tests.identity_helpers import PASSWORD, make_staff

MOBILE = {"X-ClassHive-Client": "mobile"}


async def _signin(client: AsyncClient, phone: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login/password",
        headers=MOBILE,
        json={"identifier": phone, "password": PASSWORD},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_set_up_authenticator_then_sign_in_with_it_and_recovery_code(
    client: AsyncClient,
) -> None:
    s = await make_staff()
    auth = {"Authorization": f"Bearer {(await _signin(client, s.phone))['access_token']}"}
    setup = await client.post("/api/v1/me/mfa/totp", headers=auth)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/ClassHive")
    wrong = await client.post("/api/v1/me/mfa/totp/confirm", headers=auth, json={"code": "000000"})
    assert wrong.status_code == 422
    ok = await client.post(
        "/api/v1/me/mfa/totp/confirm", headers=auth, json={"code": pyotp.TOTP(secret).now()}
    )
    assert ok.status_code == 200, ok.text
    codes = ok.json()["recovery_codes"]
    assert len(codes) == 10
    # Next sign-in asks for the second factor; a recovery code works once.
    step = await _signin(client, s.phone)
    assert step["status"] == "mfa_required"
    r = await client.post(
        "/api/v1/auth/login/mfa", json={"ticket": step["ticket"], "code": codes[0]}
    )
    assert r.status_code == 200, r.text
    step = await _signin(client, s.phone)
    again = await client.post(
        "/api/v1/auth/login/mfa", json={"ticket": step["ticket"], "code": codes[0]}
    )
    assert again.status_code == 401


async def test_role_required_mfa_gives_setup_only_token(client: AsyncClient) -> None:
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.models import Credential, UserAccount
    from app.modules.identity.tokens import decode_access_token

    s = await make_staff()
    async with unit_of_work() as db:
        await apply_tenant(db, s.org_id)
        acct = await db.get(UserAccount, s.account_id)
        assert acct is not None
        acct.mfa_required = True
    out = await _signin(client, s.phone)
    assert out["status"] == "signed_in"
    assert decode_access_token(out["access_token"]).mfa_setup_only is True
    auth = {"Authorization": f"Bearer {out['access_token']}"}
    secret = (await client.post("/api/v1/me/mfa/totp", headers=auth)).json()["secret"]
    await client.post(
        "/api/v1/me/mfa/totp/confirm", headers=auth, json={"code": pyotp.TOTP(secret).now()}
    )
    refreshed = await client.post(
        "/api/v1/auth/refresh", headers=MOBILE, json={"refresh_token": out["refresh_token"]}
    )
    assert decode_access_token(refreshed.json()["access_token"]).mfa_setup_only is False
    still_setup = await client.delete("/api/v1/me/mfa/totp", headers=auth)
    assert still_setup.json()["error"]["code"] == "auth.mfa_setup_required"
    full = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    removal = await client.delete("/api/v1/me/mfa/totp", headers=full)
    assert removal.status_code == 422
    assert removal.json()["error"]["code"] == "mfa.required_by_role"
    async with unit_of_work() as db:
        await apply_tenant(db, s.org_id)
        from sqlalchemy import select

        cred = (await db.execute(select(Credential).where(Credential.type == "totp"))).scalar_one()
        assert secret not in cred.secret  # stored encrypted


async def test_password_change_signs_out_other_sessions(client: AsyncClient) -> None:
    s = await make_staff()
    a = await _signin(client, s.phone)
    b = await _signin(client, s.phone)
    auth_a = {"Authorization": f"Bearer {a['access_token']}"}
    sessions = (await client.get("/api/v1/me/sessions", headers=auth_a)).json()
    assert len(sessions) == 2
    assert sum(x["current"] for x in sessions) == 1
    bad = await client.post(
        "/api/v1/me/password",
        headers=auth_a,
        json={"current_password": "nope-nope-nope", "new_password": "x"},
    )
    assert bad.status_code == 422
    ok = await client.post(
        "/api/v1/me/password",
        headers=auth_a,
        json={"current_password": PASSWORD, "new_password": "brand-new-phrase-77"},
    )
    assert ok.status_code == 200, ok.text
    gone = await client.get(
        "/api/v1/me/sessions", headers={"Authorization": f"Bearer {b['access_token']}"}
    )
    assert gone.status_code == 401
    still = await client.get("/api/v1/me/sessions", headers=auth_a)
    assert still.status_code == 200
