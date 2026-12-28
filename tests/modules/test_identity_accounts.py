import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.tenant import apply_tenant
from app.core.http.errors import ValidationFailed
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.lookup import find_login
from app.modules.identity.models import Credential, LoginIdentity, UserAccount
from app.modules.identity.normalise import normalise_email, normalise_identifier, normalise_phone
from tests.factories import make_org


def test_phone_normalising() -> None:
    assert normalise_phone("98765 43210") == "+919876543210"
    assert normalise_phone("+91-98765-43210") == "+919876543210"
    assert normalise_phone("+44 20 7946 0958") == "+442079460958"
    with pytest.raises(ValidationFailed):
        normalise_phone("12345")


def test_email_and_identifier() -> None:
    assert normalise_email("  Asha.Verma@Example.COM ") == "asha.verma@example.com"
    assert normalise_identifier("9876543210") == ("phone", "+919876543210")
    assert normalise_identifier("a@b.in") == ("email", "a@b.in")


async def test_new_account_is_invited_with_no_password(db: AsyncSession) -> None:
    org = await make_org(db)
    acct = await create_account(db, org, NewAccount("Asha", "staff", phone="9876543210"))
    assert acct.status == "invited"
    creds = (await db.execute(select(func.count()).select_from(Credential))).scalar_one()
    assert creds == 0


async def test_login_lookup_spans_orgs_for_exact_identifier_only(db: AsyncSession) -> None:
    a = await make_org(db, "A")
    b = await make_org(db, "B")
    await create_account(db, a, NewAccount("Ravi", "guardian", phone="9123456780"))
    await create_account(db, b, NewAccount("Ravi", "guardian", phone="9123456780"))
    await create_account(db, b, NewAccount("Meera", "guardian", phone="9000000001"))
    await apply_tenant(db, None)
    matches = await find_login(db, "+919123456780")
    assert {m.org_id for m in matches} == {a, b}
    # Nothing else is readable once the lookup ends.
    total = (await db.execute(select(func.count()).select_from(LoginIdentity))).scalar_one()
    assert total == 0
    assert await find_login(db, "+910000000000") == []


async def test_identity_tables_isolated(db: AsyncSession) -> None:
    a = await make_org(db, "A")
    b = await make_org(db, "B")
    await create_account(db, a, NewAccount("X", "staff", email="x@a.in"))
    await create_account(db, b, NewAccount("Y", "staff", email="y@b.in"))
    await apply_tenant(db, a)
    accounts = (await db.execute(select(func.count()).select_from(UserAccount))).scalar_one()
    identities = (await db.execute(text("SELECT identifier FROM login_identity"))).scalars()
    assert accounts == 1
    assert list(identities) == ["x@a.in"]


async def test_cannot_insert_identity_into_other_org(db: AsyncSession) -> None:
    from sqlalchemy.exc import DBAPIError

    a = await make_org(db, "A")
    b = await make_org(db, "B")
    acct = await create_account(db, b, NewAccount("Y", "staff", email="y@b.in"))
    await apply_tenant(db, a)
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.begin_nested():
            await db.execute(
                text(
                    "INSERT INTO login_identity (id, org_id, account_id, kind, identifier, "
                    "verified) VALUES (gen_random_uuid(), :b, :acct, 'email', 'evil@x.in', true)"
                ),
                {"b": b, "acct": acct.id},
            )
