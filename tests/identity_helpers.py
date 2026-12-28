"""Create signed-in-ready accounts for HTTP tests."""

import random
import uuid
from dataclasses import dataclass

from app.core.db.ids import uuid7
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.identity import totp
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.invites import set_password
from app.modules.identity.models import Credential, UserAccount
from tests.factories import make_org

PASSWORD = "a-long-unique-phrase-42"


def random_phone() -> str:
    return f"9{random.randint(100_000_000, 999_999_999)}"


@dataclass
class Made:
    org_id: uuid.UUID
    account_id: uuid.UUID
    phone: str
    totp_secret: str | None = None


async def make_staff(
    org_id: uuid.UUID | None = None,
    *,
    mfa: bool = False,
    phone: str | None = None,
    password: str = PASSWORD,
) -> Made:
    phone = phone or random_phone()
    async with unit_of_work() as db:
        org = org_id or await make_org(db)
        await apply_tenant(db, org)
        acct = await create_account(
            db, org, NewAccount("Staff", "staff", phone=phone, mfa_required=mfa)
        )
        acct.status = "active"
        await set_password(db, acct, password)
        secret = None
        if mfa:
            secret = totp.new_secret()
            db.add(
                Credential(
                    id=uuid7(),
                    org_id=org,
                    account_id=acct.id,
                    type="totp",
                    secret=totp.encrypt_secret(secret),
                    confirmed=True,
                )
            )
    return Made(org, acct.id, phone, secret)


async def make_guardian(org_id: uuid.UUID | None = None, *, phone: str | None = None) -> Made:
    phone = phone or random_phone()
    async with unit_of_work() as db:
        org = org_id or await make_org(db)
        acct = await create_account(db, org, NewAccount("Parent", "guardian", phone=phone))
    return Made(org, acct.id, phone)


async def account(org_id: uuid.UUID, account_id: uuid.UUID) -> UserAccount:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        acct = await db.get(UserAccount, account_id)
        assert acct is not None
        return acct


async def token_for(
    org_id: uuid.UUID, account_id: uuid.UUID, impersonated_by: uuid.UUID | None = None
) -> str:
    """A real session and access token for an account, without going through sign-in."""
    from app.modules.identity.sessions import ClientInfo, start_session

    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        acct = await db.get(UserAccount, account_id)
        assert acct is not None
        if acct.mfa_required and await totp.totp_credential(db, acct.id) is None:
            db.add(
                Credential(
                    id=uuid7(),
                    org_id=org_id,
                    account_id=acct.id,
                    type="totp",
                    secret=totp.encrypt_secret(totp.new_secret()),
                    confirmed=True,
                )
            )
            await db.flush()
        issued = await start_session(
            db, acct, ClientInfo(ip="127.0.0.1", platform="web"), impersonated_by=impersonated_by
        )
    return issued.access_token


def bearer(token: str, school: uuid.UUID | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}"}
    if school:
        h["X-School-Id"] = str(school)
    return h
