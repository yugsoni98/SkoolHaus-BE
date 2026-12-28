import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.http.errors import ValidationFailed
from app.modules.identity import otp
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.invites import (
    accept_invite,
    confirm_reset,
    request_reset,
    send_invite,
)
from app.modules.identity.models import Credential
from app.modules.identity.passwords import (
    check_password_rules,
    hash_password,
    verify_password,
)
from tests.factories import make_org


def test_password_rules() -> None:
    check_password_rules("a-long-unique-phrase-42")
    for bad, code in [
        ("short", "password.too_short"),
        ("1234567890", "password.too_common"),
        ("1q2w3e4r5t", "password.too_common"),
        ("Basketball", "password.too_common"),
    ]:
        with pytest.raises(ValidationFailed) as e:
            check_password_rules(bad)
        assert e.value.code == code
    with pytest.raises(ValidationFailed) as e:
        check_password_rules("my919876543210pw", identifiers=("+919876543210",))
    assert e.value.code == "password.has_identifier"


def test_argon2id_hash_round_trip() -> None:
    h = hash_password("correct horse battery")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct horse battery")
    assert not verify_password(h, "wrong")
    assert not verify_password("not-a-hash", "x")


def _last_code(destination: str) -> str:
    return otp.fake_inbox()[destination][-1]


async def test_invite_sets_password_and_activates() -> None:
    async with unit_of_work() as db:
        org = await make_org(db)
        acct = await create_account(db, org, NewAccount("Asha", "staff", phone="9811111111"))
        challenge = await send_invite(db, acct)
    code = _last_code("+919811111111")
    async with unit_of_work() as db:
        activated = await accept_invite(db, challenge, code, "a-long-unique-phrase-42")
        assert activated.status == "active"
        await apply_tenant(db, org)
        cred = (await db.execute(select(Credential))).scalar_one()
        assert cred.secret.startswith("$argon2id$")
        assert "a-long-unique-phrase-42" not in cred.secret
    # The same code cannot be used twice.
    async with unit_of_work() as db:
        with pytest.raises(ValidationFailed):
            await accept_invite(db, challenge, code, "a-long-unique-phrase-43")


async def test_five_wrong_codes_end_challenge_even_though_requests_failed() -> None:
    async with unit_of_work() as db:
        challenge = await otp.create_challenge(db, "sign_in", "+919822222222")
    code = _last_code("+919822222222")
    for _ in range(5):
        async with unit_of_work() as db:
            with pytest.raises(ValidationFailed):
                await otp.verify_challenge(
                    db, challenge, "000000" if code != "000000" else "1", "sign_in"
                )
    async with unit_of_work() as db:
        with pytest.raises(ValidationFailed):
            await otp.verify_challenge(db, challenge, code, "sign_in")


async def test_wrong_purpose_is_refused() -> None:
    async with unit_of_work() as db:
        challenge = await otp.create_challenge(db, "invite", "+919833333333")
    code = _last_code("+919833333333")
    async with unit_of_work() as db:
        with pytest.raises(ValidationFailed):
            await otp.verify_challenge(db, challenge, code, "reset")


async def test_reset_only_sends_for_existing_staff() -> None:
    otp.fake_inbox().pop("nobody@example.in", None)
    async with unit_of_work() as db:
        cid = await request_reset(db, "nobody@example.in")
    assert isinstance(cid, uuid.UUID)
    assert "nobody@example.in" not in otp.fake_inbox()

    async with unit_of_work() as db:
        org = await make_org(db)
        acct = await create_account(db, org, NewAccount("Ravi", "staff", email="ravi@school.in"))
        ch = await send_invite(db, acct)
    async with unit_of_work() as db:
        await accept_invite(db, ch, _last_code("ravi@school.in"), "first-good-phrase-11")
    async with unit_of_work() as db:
        rid = await request_reset(db, "Ravi@School.in")
    async with unit_of_work() as db:
        changed = await confirm_reset(
            db, rid, _last_code("ravi@school.in"), "second-good-phrase-22"
        )
    assert [a.id for a in changed] == [acct.id]


async def test_owner_role_cannot_read_credentials_without_tenant(db: AsyncSession) -> None:
    rows = (await db.execute(text("SELECT count(*) FROM credential"))).scalar_one()
    assert rows == 0
