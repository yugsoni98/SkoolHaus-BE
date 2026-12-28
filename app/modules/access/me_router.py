"""/api/v1/me: who am I, what may I do, which modules are on for my school."""

from typing import Any

from fastapi import APIRouter, Request

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.modules.catalogue import enabled_for_school
from app.modules.access.actor import CurrentActor, self_only
from app.modules.access.schemas import MeOut, MyPermissionsOut
from app.modules.identity.models import Person, UserAccount
from app.modules.identity.totp import totp_credential

router = APIRouter()


@router.get("", response_model=MeOut, dependencies=[self_only()])
async def me(actor: CurrentActor, db: TenantDB) -> MeOut:
    account = await db.get(UserAccount, actor.account_id)
    person = await db.get(Person, account.person_id) if account else None
    if account is None or person is None:
        raise NotFound()
    cred = await totp_credential(db, account.id)
    return MeOut(
        account_id=account.id,
        org_id=account.org_id,
        kind=account.kind,
        first_name=person.first_name,
        last_name=person.last_name,
        preferred_language=person.preferred_language,
        mfa_enabled=bool(cred and cred.confirmed),
        supported_by=actor.impersonated_by,
    )


@router.get("/permissions", response_model=MyPermissionsOut, dependencies=[self_only()])
async def my_permissions(actor: CurrentActor) -> MyPermissionsOut:
    return MyPermissionsOut(
        codes={
            c: {"organisation": s.org, "schools": sorted(map(str, s.schools)), "own": s.own}
            for c, s in actor.perms.codes.items()
        },
        roles=sorted(actor.perms.templates),
    )


@router.get("/modules", dependencies=[self_only()])
async def my_modules(
    request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, list[dict[str, Any]]]:
    if actor.current_school_id is None:
        return {"items": []}
    items = await enabled_for_school(db, request.app.state.registry, actor.current_school_id)
    return {"items": items}
