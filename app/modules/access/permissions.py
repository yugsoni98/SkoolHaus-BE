"""What an account may do, and where. Computed from role assignments, cached in Redis."""

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.modules.access.models import Role, RoleAssignment, RolePermission
from app.modules.identity.models import UserAccount

CACHE_TTL = 3600


@dataclass(frozen=True)
class Scope:
    org: bool = False
    schools: frozenset[uuid.UUID] = frozenset()
    own: bool = False  # self scope: only the account's own records

    def merge(self, other: "Scope") -> "Scope":
        return Scope(self.org or other.org, self.schools | other.schools, self.own or other.own)

    def covers_school(self, school_id: uuid.UUID) -> bool:
        return self.org or school_id in self.schools

    def contains(self, other: "Scope") -> bool:
        """True when everything `other` reaches, this scope reaches too."""
        if self.org:
            return True
        if other.org:
            return False
        return other.schools <= self.schools and (self.own or not other.own)


@dataclass(frozen=True)
class Effective:
    codes: dict[str, Scope] = field(default_factory=dict)
    templates: frozenset[str] = frozenset()

    def has(self, code: str) -> bool:
        return code in self.codes

    def scope(self, code: str) -> Scope:
        return self.codes.get(code, Scope())

    def to_json(self) -> str:
        return json.dumps(
            {
                "codes": {
                    c: {"org": s.org, "schools": sorted(map(str, s.schools)), "own": s.own}
                    for c, s in self.codes.items()
                },
                "templates": sorted(self.templates),
            }
        )

    @staticmethod
    def from_json(raw: str) -> "Effective":
        data = json.loads(raw)
        return Effective(
            codes={
                c: Scope(v["org"], frozenset(uuid.UUID(x) for x in v["schools"]), v["own"])
                for c, v in data["codes"].items()
            },
            templates=frozenset(data["templates"]),
        )


def scope_from_assignment(scope_type: str, school_ids: Iterable[str]) -> Scope:
    if scope_type == "organisation":
        return Scope(org=True)
    if scope_type == "schools":
        return Scope(schools=frozenset(uuid.UUID(s) for s in school_ids))
    if scope_type == "self":
        return Scope(own=True)
    # sections and children need B2 and B3 links; until then they reach nothing.
    return Scope()


def _key(org_id: uuid.UUID, account_id: uuid.UUID) -> str:
    return f"perms:{org_id}:{account_id}"


async def compute(session: AsyncSession, account_id: uuid.UUID) -> Effective:
    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(
                RoleAssignment.scope_type,
                RoleAssignment.school_ids,
                Role.template_key,
                RolePermission.code,
            )
            .join(Role, Role.id == RoleAssignment.role_id)
            .outerjoin(RolePermission, RolePermission.role_id == Role.id)
            .where(
                RoleAssignment.account_id == account_id,
                RoleAssignment.valid_from <= now,
                or_(RoleAssignment.valid_until.is_(None), RoleAssignment.valid_until > now),
            )
        )
    ).all()
    codes: dict[str, Scope] = {}
    templates: set[str] = set()
    for scope_type, school_ids, template_key, code in rows:
        if template_key:
            templates.add(template_key)
        if code is None:
            continue
        scope = scope_from_assignment(scope_type, school_ids or [])
        codes[code] = codes[code].merge(scope) if code in codes else scope
    return Effective(codes, frozenset(templates))


async def effective(session: AsyncSession, org_id: uuid.UUID, account_id: uuid.UUID) -> Effective:
    r = get_redis()
    cached = await r.get(_key(org_id, account_id))
    if cached:
        return Effective.from_json(cached if isinstance(cached, str) else cached.decode())
    eff = await compute(session, account_id)
    await r.set(_key(org_id, account_id), eff.to_json(), ex=CACHE_TTL)
    return eff


async def invalidate(
    session: AsyncSession, org_id: uuid.UUID, account_ids: Iterable[uuid.UUID]
) -> None:
    ids = list(set(account_ids))
    if not ids:
        return
    await session.execute(
        update(UserAccount)
        .where(UserAccount.id.in_(ids))
        .values(perm_version=UserAccount.perm_version + 1)
    )
    await get_redis().delete(*[_key(org_id, a) for a in ids])
