"""The signed-in Actor: verified token, live permissions, and the checks routes declare."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request

from app.core import ratelimit
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant
from app.core.http.context import set_request_actor
from app.core.http.deps import set_tenant_resolver
from app.core.http.errors import Forbidden, ValidationFailed
from app.modules.access import permissions
from app.modules.access.permissions import Effective, Scope
from app.modules.access.service import Grantor
from app.modules.identity.deps import bearer_claims


@dataclass(frozen=True)
class Actor:
    account_id: uuid.UUID
    org_id: uuid.UUID
    session_id: uuid.UUID
    kind: str
    perms: Effective
    impersonated_by: uuid.UUID | None
    current_school_id: uuid.UUID | None

    def has(self, code: str) -> bool:
        return self.perms.has(code)

    def scope_for(self, code: str) -> Scope:
        return self.perms.scope(code)

    def can(self, code: str, school_id: uuid.UUID | None = None) -> bool:
        if not self.has(code):
            return False
        return school_id is None or self.scope_for(code).covers_school(school_id)

    def grantor(self) -> Grantor:
        """For role and access changes, which are never allowed during support."""
        not_during_support(self)
        return Grantor(self.account_id, self.org_id, self.perms)

    def tenant(self, request_id: str | None = None) -> TenantContext:
        return TenantContext(
            org_id=self.org_id,
            school_ids=(),
            user_id=self.account_id,
            request_id=request_id,
            current_school_id=self.current_school_id,
        )


async def _load_actor(request: Request) -> Actor:
    cached = getattr(request.state, "actor", None)
    if isinstance(cached, Actor):
        return cached
    claims = await bearer_claims(request)
    if claims.mfa_setup_only:
        raise Forbidden("Set up your authenticator app first", code="auth.mfa_setup_required")
    await ratelimit.hit(f"rl:acct:{claims.account_id}", 600, 60)
    await ratelimit.hit(f"rl:org:{claims.org_id}", 6000, 60)
    async with unit_of_work() as db:
        await apply_tenant(db, claims.org_id)
        eff = await permissions.effective(db, claims.org_id, claims.account_id)
        if claims.impersonated_by is not None:
            eff = await permissions.without_sensitive(db, eff)
        eff = eff.within(await permissions.org_schools(db, claims.org_id))
    school_raw = request.headers.get("x-school-id")
    school_id = None
    if school_raw:
        try:
            school_id = uuid.UUID(school_raw)
        except ValueError as exc:
            raise ValidationFailed("X-School-Id must be a UUID") from exc
        if not any(s.touches_school(school_id) for s in eff.codes.values()):
            raise Forbidden("You have no access to this school", code="access.school_denied")
    actor = Actor(
        claims.account_id,
        claims.org_id,
        claims.session_id,
        claims.kind,
        eff,
        claims.impersonated_by,
        school_id,
    )
    request.state.actor = actor
    set_request_actor(actor.account_id, actor.kind, actor.impersonated_by)
    return actor


async def get_actor(request: Request) -> Actor:
    return await _load_actor(request)


CurrentActor = Annotated[Actor, Depends(get_actor)]


async def _resolve_tenant(request: Request) -> TenantContext:
    actor = await _load_actor(request)
    return actor.tenant(getattr(request.state, "request_id", None))


set_tenant_resolver(_resolve_tenant)


def require(*codes: str) -> Any:
    """Route dependency: 403 access.denied unless the actor holds every code."""

    async def _check(actor: CurrentActor) -> None:
        missing = [c for c in codes if not actor.has(c)]
        if missing:
            raise Forbidden(details={"missing": missing})

    _check.__skoolhaus_guard__ = True  # type: ignore[attr-defined]
    _check.__skoolhaus_codes__ = codes  # type: ignore[attr-defined]
    return Depends(_check)


def self_only(*, setup_ok: bool = False, not_in_support: bool = False) -> Any:
    """Route dependency for routes about the caller's own account. `setup_ok` lets a token
    that may only set up MFA through; `not_in_support` refuses impersonated sessions."""

    async def _check(request: Request) -> None:
        if setup_ok:
            claims = await bearer_claims(request)
            supported_by = claims.impersonated_by
        else:
            supported_by = (await _load_actor(request)).impersonated_by
        if not_in_support and supported_by is not None:
            raise Forbidden("Not allowed while supporting a school", code="auth.not_during_support")

    _check.__skoolhaus_guard__ = True  # type: ignore[attr-defined]
    return Depends(_check)


def not_during_support(actor: Actor) -> None:
    if actor.impersonated_by is not None:
        raise Forbidden("Not allowed while supporting a school", code="auth.not_during_support")


def maker_checker(maker_id: uuid.UUID | None, checker_id: uuid.UUID) -> None:
    if maker_id is not None and maker_id == checker_id:
        raise Forbidden(
            "The person who made a request can't approve it", code="access.maker_is_checker"
        )


GuardFn = Callable[..., Awaitable[None]]
