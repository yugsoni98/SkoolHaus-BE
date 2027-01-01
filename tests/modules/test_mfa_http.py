import pyotp
from httpx import AsyncClient

from tests.identity_helpers import PASSWORD, Made, make_staff

MOBILE = {"X-SkoolHaus-Client": "mobile"}


async def _signin(client: AsyncClient, phone: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login/password",
        headers=MOBILE,
        json={"identifier": phone, "password": PASSWORD},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _verify_phone(org_id, account_id) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import update

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.models import LoginIdentity

    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        await db.execute(
            update(LoginIdentity)
            .where(LoginIdentity.account_id == account_id)
            .values(verified=True)
        )


async def _setup_code(client: AsyncClient, auth: dict, phone: str) -> dict:
    """Send the setup code to the account's phone and read it from the test inbox."""
    from app.modules.identity.otp import fake_inbox

    r = await client.post("/api/v1/me/mfa/totp/code", headers=auth)
    assert r.status_code == 200, r.text
    return {"challenge_id": r.json()["challenge_id"], "code": fake_inbox()[f"+91{phone}"][-1]}


async def test_set_up_authenticator_then_sign_in_with_it_and_recovery_code(
    client: AsyncClient,
) -> None:
    s = await make_staff()
    auth = {"Authorization": f"Bearer {(await _signin(client, s.phone))['access_token']}"}
    setup = await client.post("/api/v1/me/mfa/totp", headers=auth)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/SkoolHaus")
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
    await _verify_phone(s.org_id, s.account_id)
    out = await _signin(client, s.phone)
    assert out["status"] == "signed_in"
    assert decode_access_token(out["access_token"]).mfa_setup_only is True
    auth = {"Authorization": f"Bearer {out['access_token']}"}
    proof = await _setup_code(client, auth, s.phone)
    secret = (await client.post("/api/v1/me/mfa/totp", headers=auth, json=proof)).json()["secret"]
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


async def _mfa_required_staff() -> Made:
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.models import UserAccount

    s = await make_staff()
    async with unit_of_work() as db:
        await apply_tenant(db, s.org_id)
        acct = await db.get(UserAccount, s.account_id)
        assert acct is not None
        acct.mfa_required = True
    return s


async def test_setup_only_sign_in_must_prove_the_phone_before_adding_an_authenticator(
    client: AsyncClient,
) -> None:
    from app.modules.identity.otp import fake_inbox

    s = await _mfa_required_staff()
    # A stolen password alone: the setup is refused until a code to the phone is given.
    auth = {"Authorization": f"Bearer {(await _signin(client, s.phone))['access_token']}"}
    r = await client.post("/api/v1/me/mfa/totp", headers=auth)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "auth.mfa_setup_code_required"
    # No confirmed phone or email: no code can be sent.
    r = await client.post("/api/v1/me/mfa/totp/code", headers=auth)
    assert r.json()["error"]["code"] == "auth.mfa_setup_no_contact"
    await _verify_phone(s.org_id, s.account_id)
    r = await client.post("/api/v1/me/mfa/totp/code", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["sent_to"].endswith(s.phone[-4:])
    cid = r.json()["challenge_id"]
    code = fake_inbox()[f"+91{s.phone}"][-1]
    # The code belongs to this sign-in: another session can't use it.
    other = {"Authorization": f"Bearer {(await _signin(client, s.phone))['access_token']}"}
    r = await client.post(
        "/api/v1/me/mfa/totp", headers=other, json={"challenge_id": cid, "code": code}
    )
    assert r.status_code == 422
    r = await client.post("/api/v1/me/mfa/totp/code", headers=auth)
    cid, code = r.json()["challenge_id"], fake_inbox()[f"+91{s.phone}"][-1]
    wrong = "000000" if code != "000000" else "111111"
    r = await client.post(
        "/api/v1/me/mfa/totp", headers=auth, json={"challenge_id": cid, "code": wrong}
    )
    assert r.status_code == 422
    r = await client.post(
        "/api/v1/me/mfa/totp", headers=auth, json={"challenge_id": cid, "code": code}
    )
    assert r.status_code == 200, r.text
    # Starting again in the same sign-in doesn't need another code.
    again = await client.post("/api/v1/me/mfa/totp", headers=auth)
    assert again.status_code == 200, again.text
    ok = await client.post(
        "/api/v1/me/mfa/totp/confirm",
        headers=auth,
        json={"code": pyotp.TOTP(again.json()["secret"]).now()},
    )
    assert ok.status_code == 200, ok.text


async def test_sign_in_just_after_accepting_the_invite_needs_no_setup_code(
    client: AsyncClient,
) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.accounts import NewAccount, create_account
    from app.modules.identity.invites import accept_invite, send_invite
    from app.modules.identity.models import UserAccount
    from app.modules.identity.otp import fake_inbox
    from tests.factories import make_org
    from tests.identity_helpers import random_phone

    phone = random_phone()
    async with unit_of_work() as db:
        org = await make_org(db)
        await apply_tenant(db, org)
        acct = await create_account(
            db, org, NewAccount("New", "staff", phone=phone, mfa_required=True)
        )
        challenge = await send_invite(db, acct)
    async with unit_of_work() as db:
        await accept_invite(db, challenge, fake_inbox()[f"+91{phone}"][-1], PASSWORD)
    auth = {"Authorization": f"Bearer {(await _signin(client, phone))['access_token']}"}
    r = await client.post("/api/v1/me/mfa/totp", headers=auth)
    assert r.status_code == 200, r.text
    # Half an hour later the invite no longer counts as proof.
    async with unit_of_work() as db:
        await apply_tenant(db, org)
        await db.execute(
            update(UserAccount)
            .where(UserAccount.id == acct.id)
            .values(invite_accepted_at=datetime.now(UTC) - timedelta(minutes=31))
        )
    later = {"Authorization": f"Bearer {(await _signin(client, phone))['access_token']}"}
    r = await client.post("/api/v1/me/mfa/totp", headers=later)
    assert r.json()["error"]["code"] == "auth.mfa_setup_code_required"


async def test_local_set_password_counts_as_accepting_the_invite(client: AsyncClient) -> None:
    from app.cli import set_password
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.accounts import NewAccount, create_account
    from tests.factories import make_org
    from tests.identity_helpers import random_phone

    phone = random_phone()
    async with unit_of_work() as db:
        org = await make_org(db)
        await apply_tenant(db, org)
        await create_account(db, org, NewAccount("New", "staff", phone=phone, mfa_required=True))
    assert await set_password(phone, PASSWORD) == 0
    auth = {"Authorization": f"Bearer {(await _signin(client, phone))['access_token']}"}
    assert (await client.post("/api/v1/me/mfa/totp", headers=auth)).status_code == 200
