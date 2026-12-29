import pyotp
import pytest
from httpx import AsyncClient

from app.modules.identity.otp import fake_inbox
from tests.identity_helpers import PASSWORD, make_guardian, make_staff

WEB = {"X-SkoolHaus-Client": "web", "Origin": "http://localhost:5173"}
MOBILE = {"X-SkoolHaus-Client": "mobile"}


async def _login(
    client: AsyncClient, phone: str, password: str = PASSWORD, headers: dict[str, str] | None = None
) -> dict:
    r = await client.post(
        "/api/v1/auth/login/password",
        json={"identifier": phone, "password": password},
        headers=headers or {},
    )
    return {**r.json(), "_code": r.status_code, "_cookies": dict(r.cookies)}


async def test_staff_password_sign_in_web_sets_cookie(client: AsyncClient) -> None:
    s = await make_staff()
    out = await _login(client, s.phone)
    assert out["_code"] == 200
    assert out["status"] == "signed_in"
    assert out["access_token"]
    assert out["refresh_token"] is None  # web keeps it in an HttpOnly cookie
    assert "sh_refresh" in out["_cookies"]
    assert PASSWORD not in str(out)
    assert "hash" not in str(out).lower()


async def test_unknown_and_wrong_password_look_the_same(client: AsyncClient) -> None:
    s = await make_staff()
    wrong = await _login(client, s.phone, "not-the-right-one-99")
    unknown = await _login(client, "9000000009", "not-the-right-one-99")
    assert wrong["_code"] == unknown["_code"] == 401
    assert wrong["error"]["code"] == unknown["error"]["code"] == "auth.login_failed"
    assert wrong["error"]["message"] == unknown["error"]["message"]


async def test_five_failures_lock_the_identifier(client: AsyncClient) -> None:
    s = await make_staff()
    for _ in range(5):
        assert (await _login(client, s.phone, "wrong-wrong-wrong-1"))["_code"] == 401
    locked = await _login(client, s.phone)
    assert locked["_code"] == 429
    assert locked["error"]["code"] == "request.rate_limited"


async def test_mfa_required_flow(client: AsyncClient) -> None:
    s = await make_staff(mfa=True)
    first = await _login(client, s.phone)
    assert first["_code"] == 200
    assert first["status"] == "mfa_required"
    assert first["access_token"] is None
    assert first["ticket"]
    assert s.totp_secret is not None
    bad = await client.post(
        "/api/v1/auth/login/mfa", json={"ticket": first["ticket"], "code": "000000"}
    )
    assert bad.status_code in (401, 422)
    again = await _login(client, s.phone)
    code = pyotp.TOTP(s.totp_secret).now()
    ok = await client.post("/api/v1/auth/login/mfa", json={"ticket": again["ticket"], "code": code})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "signed_in"
    # The same code can't be used twice.
    third = await _login(client, s.phone)
    replay = await client.post(
        "/api/v1/auth/login/mfa", json={"ticket": third["ticket"], "code": code}
    )
    assert replay.status_code == 401


async def test_guardian_otp_sign_in_mobile(client: AsyncClient) -> None:
    g = await make_guardian()
    r = await client.post("/api/v1/auth/otp/request", json={"phone": g.phone})
    assert r.status_code == 200
    code = fake_inbox()[f"+91{g.phone}"][-1]
    v = await client.post(
        "/api/v1/auth/otp/verify",
        headers=MOBILE,
        json={"challenge_id": r.json()["challenge_id"], "code": code},
    )
    assert v.status_code == 200, v.text
    body = v.json()
    assert body["status"] == "signed_in"
    assert body["refresh_token"]  # mobile gets it in the body


async def test_otp_request_same_answer_for_unknown_number(client: AsyncClient) -> None:
    r = await client.post("/api/v1/auth/otp/request", json={"phone": "9888777666"})
    assert r.status_code == 200
    assert "+919888777666" not in fake_inbox()


async def test_phone_in_two_orgs_chooses_organisation(client: AsyncClient) -> None:
    g1 = await make_guardian()
    g2 = await make_guardian(phone=g1.phone)
    r = await client.post("/api/v1/auth/otp/request", json={"phone": g1.phone})
    code = fake_inbox()[f"+91{g1.phone}"][-1]
    v = (
        await client.post(
            "/api/v1/auth/otp/verify", json={"challenge_id": r.json()["challenge_id"], "code": code}
        )
    ).json()
    assert v["status"] == "choose_organisation"
    assert {o["org_id"] for o in v["options"]} == {str(g1.org_id), str(g2.org_id)}
    pick = await client.post(
        "/api/v1/auth/select-org", json={"ticket": v["ticket"], "account_id": str(g2.account_id)}
    )
    assert pick.status_code == 200
    assert pick.json()["status"] == "signed_in"


async def test_refresh_needs_client_header_and_origin(client: AsyncClient) -> None:
    s = await make_staff()
    out = await _login(client, s.phone, headers=WEB)
    cookie = out["_cookies"]["sh_refresh"]
    client.cookies.set("sh_refresh", cookie, path="/api/v1/auth")
    no_header = await client.post("/api/v1/auth/refresh")
    assert no_header.status_code == 403
    bad_origin = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-SkoolHaus-Client": "web", "Origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403
    ok = await client.post("/api/v1/auth/refresh", headers=WEB)
    assert ok.status_code == 200, ok.text
    client.cookies.clear()


async def test_logout_revokes_access_token_at_once(client: AsyncClient) -> None:
    s = await make_staff()
    out = await _login(client, s.phone, headers=MOBILE)
    auth = {"Authorization": f"Bearer {out['access_token']}"}
    assert (await client.post("/api/v1/auth/logout-all", headers=auth)).status_code == 200
    again = await client.post("/api/v1/auth/logout-all", headers=auth)
    assert again.status_code == 401
    assert again.json()["error"]["code"] == "auth.session_revoked"
    refresh = await client.post(
        "/api/v1/auth/refresh", headers=MOBILE, json={"refresh_token": out["refresh_token"]}
    )
    assert refresh.status_code == 401


async def test_logout_with_refresh_token(client: AsyncClient) -> None:
    s = await make_staff()
    out = await _login(client, s.phone, headers=MOBILE)
    r = await client.post(
        "/api/v1/auth/logout", headers=MOBILE, json={"refresh_token": out["refresh_token"]}
    )
    assert r.status_code == 200
    refresh = await client.post(
        "/api/v1/auth/refresh", headers=MOBILE, json={"refresh_token": out["refresh_token"]}
    )
    assert refresh.status_code == 401


async def test_jwks_public(client: AsyncClient) -> None:
    r = await client.get("/api/v1/auth/.well-known/jwks.json")
    assert r.status_code == 200
    assert r.json()["keys"][0]["kty"] == "OKP"


@pytest.mark.parametrize("path", ["/api/v1/auth/login/password", "/api/v1/auth/otp/verify"])
async def test_bad_bodies_are_422(client: AsyncClient, path: str) -> None:
    r = await client.post(path, json={})
    assert r.status_code == 422


async def test_older_apps_client_header_is_still_read(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-ClassHive-Client": "web", "Origin": "http://localhost:5173"},
    )
    assert r.json()["error"]["code"] != "auth.client_header_required"
