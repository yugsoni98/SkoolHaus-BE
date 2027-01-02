"""/api/v1/identity/accounts: list, invite, lock, unlock and disable accounts."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, Forbidden, NotFound
from app.core.text import Clean, CleanOrNone
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.access.models import RoleAssignment
from app.modules.access.service import assign, check_can_act_on
from app.modules.audit.writer import audit
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.invites import send_invite
from app.modules.identity.models import Person, UserAccount
from app.modules.identity.sessions import revoke_all_for_account

router = APIRouter()


class AccountOut(BaseModel):
    id: uuid.UUID
    kind: str
    status: str
    first_name: str
    last_name: str | None
    mfa_required: bool
    last_sign_in_at: datetime | None


class InviteIn(BaseModel):
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    kind: Literal["staff", "guardian", "student"]
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=254)
    preferred_language: str = Field(default="en", max_length=8)
    role_id: uuid.UUID | None = None
    scope_type: Literal["organisation", "schools", "self"] = "schools"
    school_ids: list[uuid.UUID] = []


class InviteOut(BaseModel):
    account: AccountOut
    invite_sent: bool


class AccountPatch(BaseModel):
    action: Literal["lock", "unlock", "disable"]


def _out(a: UserAccount, p: Person) -> AccountOut:
    return AccountOut(
        id=a.id,
        kind=a.kind,
        status=a.status,
        first_name=p.first_name,
        last_name=p.last_name,
        mfa_required=a.mfa_required,
        last_sign_in_at=a.last_sign_in_at,
    )


async def _visible_ids(db: TenantDB, actor: Actor, code: str) -> set[uuid.UUID] | None:
    """None means every account in the organisation; otherwise the accounts with a role in
    one of the caller's schools."""
    scope = actor.scope_for(code)
    if scope.org:
        return None
    rows = (
        await db.execute(
            select(RoleAssignment.account_id, RoleAssignment.school_ids).where(
                RoleAssignment.scope_type == "schools"
            )
        )
    ).all()
    wanted = {str(s) for s in scope.schools}
    return {acct for acct, schools in rows if wanted & set(schools)}


async def _load(
    db: TenantDB, actor: Actor, account_id: uuid.UUID, code: str
) -> tuple[UserAccount, Person]:
    account = await db.get(UserAccount, account_id)
    visible = await _visible_ids(db, actor, code)
    if account is None or (visible is not None and account.id not in visible):
        raise NotFound(code="identity.account_not_found")
    person = await db.get(Person, account.person_id)
    assert person is not None
    return account, person


@router.get(
    "/accounts", response_model=list[AccountOut], dependencies=[require("identity.account.read")]
)
async def list_accounts(
    actor: CurrentActor,
    db: TenantDB,
    kind: Literal["staff", "guardian", "student"] | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[AccountOut]:
    stmt = (
        select(UserAccount, Person)
        .join(Person, Person.id == UserAccount.person_id)
        .order_by(UserAccount.created_at)
        .limit(limit)
    )
    if kind:
        stmt = stmt.where(UserAccount.kind == kind)
    visible = await _visible_ids(db, actor, "identity.account.read")
    if visible is not None:
        stmt = stmt.where(UserAccount.id.in_(visible))
    return [_out(a, p) for a, p in (await db.execute(stmt)).all()]


@router.post(
    "/accounts",
    response_model=InviteOut,
    status_code=201,
    dependencies=[require("identity.account.invite")],
)
async def invite_account(body: InviteIn, actor: CurrentActor, db: TenantDB) -> InviteOut:
    not_during_support(actor)
    scope = actor.scope_for("identity.account.invite")
    if not scope.org and (
        body.role_id is None
        or body.scope_type != "schools"
        or not body.school_ids
        or not all(scope.covers_school(s) for s in body.school_ids)
    ):
        raise Forbidden(
            "Invite people with a role in your own schools", code="access.scope_too_wide"
        )
    account = await create_account(
        db,
        actor.org_id,
        NewAccount(
            first_name=body.first_name,
            last_name=body.last_name,
            kind=body.kind,
            phone=body.phone,
            email=body.email,
            preferred_language=body.preferred_language,
        ),
        created_by=actor.account_id,
    )
    if body.role_id is not None:
        await assign(
            db, actor.grantor(), account.id, body.role_id, body.scope_type, body.school_ids
        )
    await send_invite(db, account)
    await audit(
        db,
        "identity.account.invited",
        target_type="account",
        target_id=account.id,
        changes={
            "kind": body.kind,
            "role_id": str(body.role_id) if body.role_id else None,
            "school_ids": [str(s) for s in body.school_ids],
        },
    )
    person = await db.get(Person, account.person_id)
    assert person is not None
    return InviteOut(account=_out(account, person), invite_sent=True)


@router.patch(
    "/accounts/{account_id}",
    response_model=AccountOut,
    dependencies=[require("identity.account.manage")],
)
async def change_account(
    account_id: uuid.UUID, body: AccountPatch, actor: CurrentActor, db: TenantDB
) -> AccountOut:
    not_during_support(actor)
    account, person = await _load(db, actor, account_id, "identity.account.manage")
    if account.id == actor.account_id:
        raise Conflict("You can't lock or disable your own account", code="identity.self_change")
    await check_can_act_on(db, actor.perms, account.id)
    if body.action == "unlock":
        if account.status == "disabled":
            raise Conflict("A disabled account stays disabled", code="identity.account_disabled")
        account.status = "active"
    else:
        account.status = "locked" if body.action == "lock" else "disabled"
        await revoke_all_for_account(db, account.id, f"account_{body.action}ed")
    await db.flush()
    await audit(
        db,
        f"identity.account.{body.action}ed",
        target_type="account",
        target_id=account.id,
        changes={"status": account.status},
    )
    return _out(account, person)
