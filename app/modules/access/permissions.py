"""What an account may do, and where. Computed from role assignments, cached in Redis."""

import json
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from sqlalchemy import or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.modules.access.models import Permission, Role, RoleAssignment, RolePermission
from app.modules.identity.models import UserAccount

CACHE_TTL = 3600


@dataclass(frozen=True)
class Scope:
    org: bool = False
    schools: frozenset[uuid.UUID] = frozenset()
    own: bool = False  # self scope: only the account's own records
    # Section scope: the sections the account teaches now, and the schools they belong to.
    sections: frozenset[uuid.UUID] = frozenset()
    section_schools: frozenset[uuid.UUID] = frozenset()
    # The schools that really belong to the organisation, set when the signed-in person is
    # loaded. An organisation-wide scope then covers only these, so a school id from another
    # organisation named in a form or header is never taken as covered. None: not bound
    # (grant checks, which compare scopes with each other).
    bound: frozenset[uuid.UUID] | None = None

    def merge(self, other: "Scope") -> "Scope":
        return Scope(
            self.org or other.org,
            self.schools | other.schools,
            self.own or other.own,
            self.sections | other.sections,
            self.section_schools | other.section_schools,
            self.bound if self.bound is not None else other.bound,
        )

    def within(self, schools: frozenset[uuid.UUID]) -> "Scope":
        return replace(self, bound=schools)

    def _ours(self, school_id: uuid.UUID) -> bool:
        return self.bound is None or school_id in self.bound

    def covers_school(self, school_id: uuid.UUID) -> bool:
        """The whole school: organisation or school scope."""
        return (self.org or school_id in self.schools) and self._ours(school_id)

    def touches_school(self, school_id: uuid.UUID) -> bool:
        """Any part of the school, including through a section the account teaches."""
        return self.covers_school(school_id) or (
            school_id in self.section_schools and self._ours(school_id)
        )

    def covers_section(self, school_id: uuid.UUID, section_id: uuid.UUID) -> bool:
        return self.covers_school(school_id) or (
            section_id in self.sections and self._ours(school_id)
        )

    def contains(self, other: "Scope") -> bool:
        """True when everything `other` reaches, this scope reaches too. A section is
        reached when this scope teaches it too, or covers its whole school."""
        if self.org:
            return True
        if other.org:
            return False
        if not other.schools <= self.schools or (other.own and not self.own):
            return False
        if other.sections <= self.sections:
            return True
        return other.section_schools <= self.schools


@dataclass(frozen=True)
class Effective:
    codes: dict[str, Scope] = field(default_factory=dict)
    templates: frozenset[str] = frozenset()

    def has(self, code: str) -> bool:
        return code in self.codes

    def within(self, schools: frozenset[uuid.UUID]) -> "Effective":
        """Every scope limited to the organisation's own schools (see Scope.bound)."""
        return Effective({c: s.within(schools) for c, s in self.codes.items()}, self.templates)

    def scope(self, code: str) -> Scope:
        return self.codes.get(code, Scope())

    def to_json(self) -> str:
        return json.dumps(
            {
                "codes": {
                    c: {
                        "org": s.org,
                        "schools": sorted(map(str, s.schools)),
                        "own": s.own,
                        "sections": sorted(map(str, s.sections)),
                        "section_schools": sorted(map(str, s.section_schools)),
                    }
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
                c: Scope(
                    v["org"],
                    frozenset(uuid.UUID(x) for x in v["schools"]),
                    v["own"],
                    frozenset(uuid.UUID(x) for x in v.get("sections", [])),
                    frozenset(uuid.UUID(x) for x in v.get("section_schools", [])),
                )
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
    # Sections are filled in by compute() from the section resolver, within the schools the
    # assignment lists. Children scope isn't built yet, so it reaches nothing.
    return Scope()


SectionResolver = Callable[[AsyncSession, uuid.UUID], Awaitable[list[tuple[uuid.UUID, uuid.UUID]]]]
_section_resolver: SectionResolver | None = None


def set_section_resolver(resolver: SectionResolver) -> None:
    """The academic module registers who teaches which (section, school) now."""
    global _section_resolver
    _section_resolver = resolver


def section_scope(taught: list[tuple[uuid.UUID, uuid.UUID]], school_ids: Iterable[str]) -> Scope:
    """The sections taught now, kept to the schools the assignment lists (none listed: every
    school, which only an organisation-wide grantor may give)."""
    allowed = {uuid.UUID(str(s)) for s in school_ids}
    kept = [(s, sc) for s, sc in taught if not allowed or sc in allowed]
    return Scope(
        sections=frozenset(s for s, _ in kept), section_schools=frozenset(sc for _, sc in kept)
    )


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
    taught: list[tuple[uuid.UUID, uuid.UUID]] = []
    if _section_resolver is not None and any(r[0] == "sections" for r in rows):
        taught = await _section_resolver(session, account_id)
    for scope_type, school_ids, template_key, code in rows:
        if template_key:
            templates.add(template_key)
        if code is None:
            continue
        scope = scope_from_assignment(scope_type, school_ids or [])
        if scope_type == "sections":
            scope = section_scope(taught, school_ids or [])
        codes[code] = codes[code].merge(scope) if code in codes else scope
    return Effective(codes, frozenset(templates))


async def without_sensitive(session: AsyncSession, eff: Effective) -> Effective:
    """What a support session sees: the account's permissions less the sensitive ones
    (full Aadhaar, health details, refunds, gateway keys and the like)."""
    rows = await session.execute(select(Permission.code).where(Permission.sensitive.is_(True)))
    drop = set(rows.scalars())
    return Effective({c: s for c, s in eff.codes.items() if c not in drop}, eff.templates)


async def org_schools(session: AsyncSession, org_id: uuid.UUID) -> frozenset[uuid.UUID]:
    """The ids of the organisation's own schools (the session is already in its tenant)."""
    rows = await session.execute(text("SELECT id FROM school WHERE org_id = :org"), {"org": org_id})
    return frozenset(rows.scalars())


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
