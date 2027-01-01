"""Roles and assignments, with the grant rules: nobody gives more than they hold."""

import uuid
from dataclasses import dataclass

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.modules.registry import ModuleRegistry
from app.modules.access import permissions as perms
from app.modules.access.models import Permission, Role, RoleAssignment, RolePermission
from app.modules.access.permissions import Effective, Scope
from app.modules.access.templates import CURRENT_VERSION, OWNER, TEMPLATES, codes_for
from app.modules.identity.models import UserAccount

SCOPE_TYPES = ("organisation", "schools", "sections", "children", "self")


@dataclass(frozen=True)
class Grantor:
    """Who is making the change, with what they hold."""

    account_id: uuid.UUID | None
    org_id: uuid.UUID
    perms: Effective
    system: bool = False  # bootstrap and platform jobs, never a school user

    def need(self, code: str) -> None:
        if not self.system and not self.perms.has(code):
            raise Forbidden(details={"missing": code})


async def sync_permissions(session: AsyncSession, registry: ModuleRegistry) -> None:
    for m in registry.manifests:
        for p in m.permissions:
            stmt = insert(Permission).values(
                code=p.code, module_key=m.key, description=p.description, sensitive=p.sensitive
            )
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Permission.code],
                    set_={
                        "description": p.description,
                        "sensitive": p.sensitive,
                        "synced_at": func.now(),
                    },
                )
            )


async def _known_codes(session: AsyncSession) -> set[str]:
    return set((await session.execute(select(Permission.code))).scalars())


async def _role_codes(session: AsyncSession, role_id: uuid.UUID) -> set[str]:
    rows = await session.execute(
        select(RolePermission.code).where(RolePermission.role_id == role_id)
    )
    return set(rows.scalars())


async def _audit(
    session: AsyncSession,
    grantor: Grantor,
    action: str,
    target_type: str,
    target_id: uuid.UUID,
    changes: dict[str, object],
) -> None:
    from app.modules.audit.writer import audit

    await audit(
        session,
        action,
        org_id=grantor.org_id,
        target_type=target_type,
        target_id=target_id,
        changes=changes,
        actor_account_id=grantor.account_id,
        actor_kind=None if grantor.account_id else "system",
    )


def _check_can_grant_codes(grantor: Grantor, codes: set[str]) -> None:
    if grantor.system:
        return
    missing = sorted(c for c in codes if not grantor.perms.has(c))
    if missing:
        raise Forbidden("You can only give permissions you hold", details={"missing": missing})


def _check_scope_per_code(grantor: Grantor, codes: set[str], wanted: Scope) -> None:
    """Each code only as far as the grantor holds it: holding a code for school A doesn't
    let anyone give it for school B or the whole organisation."""
    if grantor.system:
        return
    wider = sorted(c for c in codes if not grantor.perms.scope(c).contains(wanted))
    if wider:
        raise Forbidden(
            "That scope is wider than your own",
            code="access.scope_too_wide",
            details={"codes": wider},
        )


def _check_role_editor(grantor: Grantor, codes: set[str]) -> None:
    """Roles are shared by every school in the organisation, so only someone who manages
    roles, and holds the codes being changed, organisation-wide may create or edit them."""
    grantor.need("access.role.manage")
    if grantor.system:
        return
    if not grantor.perms.scope("access.role.manage").org:
        raise Forbidden(
            "Roles are shared by every school. Ask an organisation-wide admin to change them.",
            code="access.role_org_only",
        )
    _check_can_grant_codes(grantor, codes)
    _check_scope_per_code(grantor, codes, Scope(org=True))


async def _sensitive(session: AsyncSession, codes: set[str]) -> list[str]:
    if not codes:
        return []
    rows = await session.execute(
        select(Permission.code).where(Permission.code.in_(codes), Permission.sensitive.is_(True))
    )
    return sorted(rows.scalars())


async def seed_templates(
    session: AsyncSession, org_id: uuid.UUID, only: set[str] | None = None
) -> dict[str, Role]:
    known = await _known_codes(session)
    roles: dict[str, Role] = {}
    for t in TEMPLATES:
        if only is not None and t.key not in only:
            continue
        role = Role(
            id=uuid7(),
            org_id=org_id,
            name=t.name,
            template_key=t.key,
            system=t.system,
            mfa_required=t.mfa_required,
            template_version=CURRENT_VERSION,
        )
        session.add(role)
        await session.flush()
        for code in codes_for(t.key):
            if code in known:
                session.add(RolePermission(role_id=role.id, code=code, org_id=org_id))
        roles[t.key] = role
    await session.flush()
    return roles


async def create_role(
    session: AsyncSession,
    grantor: Grantor,
    name: dict[str, str],
    codes: set[str],
    mfa_required: bool = False,
) -> Role:
    grantor.need("access.role.manage")
    unknown = codes - await _known_codes(session)
    if unknown:
        raise ValidationFailed("Unknown permission", details={"unknown": sorted(unknown)})
    _check_role_editor(grantor, codes)
    # A role with a sensitive permission (refunds, Aadhaar, gateway keys...) always needs MFA.
    mfa_required = mfa_required or bool(await _sensitive(session, codes))
    role = Role(
        id=uuid7(),
        org_id=grantor.org_id,
        name=name,
        system=False,
        mfa_required=mfa_required,
        created_by=grantor.account_id,
    )
    session.add(role)
    await session.flush()
    for code in codes:
        session.add(RolePermission(role_id=role.id, code=code, org_id=grantor.org_id))
    await session.flush()
    await emit(session, "access.role.created", {"role_id": str(role.id)})
    await _audit(
        session,
        grantor,
        "access.role.created",
        "role",
        role.id,
        {"name": name, "codes": sorted(codes), "mfa_required": mfa_required},
    )
    return role


async def _get_role(session: AsyncSession, role_id: uuid.UUID) -> Role:
    role = await session.get(Role, role_id)
    if role is None:
        raise NotFound(code="access.role_not_found")
    return role


async def _holders(session: AsyncSession, role_id: uuid.UUID) -> list[uuid.UUID]:
    rows = await session.execute(
        select(RoleAssignment.account_id).where(RoleAssignment.role_id == role_id)
    )
    return list(rows.scalars())


async def update_role(
    session: AsyncSession,
    grantor: Grantor,
    role_id: uuid.UUID,
    name: dict[str, str] | None,
    codes: set[str] | None,
) -> Role:
    _check_role_editor(grantor, set())
    role = await _get_role(session, role_id)
    if role.system:
        raise Forbidden("This role can't be changed", code="access.role_system")
    diff: dict[str, object] = {}
    holders = await _holders(session, role.id)
    if codes is not None:
        unknown = codes - await _known_codes(session)
        if unknown:
            raise ValidationFailed("Unknown permission", details={"unknown": sorted(unknown)})
        current = await _role_codes(session, role.id)
        _check_role_editor(grantor, (codes - current) | (current - codes))
        diff["codes"] = {"added": sorted(codes - current), "removed": sorted(current - codes)}
        await session.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
        for code in codes:
            session.add(RolePermission(role_id=role.id, code=code, org_id=role.org_id))
        if not role.mfa_required and await _sensitive(session, codes):
            role.mfa_required = True
            diff["mfa_required"] = {"before": False, "after": True}
            if holders:
                await session.execute(
                    update(UserAccount).where(UserAccount.id.in_(holders)).values(mfa_required=True)
                )
    if name is not None:
        diff["name"] = {"before": role.name, "after": name}
        role.name = name
    role.updated_by = grantor.account_id
    await session.flush()
    await perms.invalidate(session, role.org_id, holders)
    await emit(session, "access.role.changed", {"role_id": str(role.id)})
    await _audit(session, grantor, "access.role.changed", "role", role.id, diff)
    return role


async def delete_role(session: AsyncSession, grantor: Grantor, role_id: uuid.UUID) -> None:
    grantor.need("access.role.manage")
    role = await _get_role(session, role_id)
    if role.system:
        raise Forbidden("This role can't be deleted", code="access.role_system")
    if await _holders(session, role.id):
        raise Conflict("Remove this role from everyone first", code="access.role_in_use")
    _check_role_editor(grantor, await _role_codes(session, role.id))
    await session.delete(role)
    await session.flush()
    await emit(session, "access.role.deleted", {"role_id": str(role_id)})
    await _audit(session, grantor, "access.role.deleted", "role", role_id, {"name": role.name})


def _reach(scope_type: str, school_ids: list[str]) -> Scope:
    """How far an assignment reaches, for checking it against the grantor's own scope. A
    sections assignment reaches every section taught in its listed schools, and with no
    schools listed, every section the person teaches anywhere."""
    if scope_type == "sections":
        if not school_ids:
            return Scope(org=True)
        return Scope(schools=frozenset(uuid.UUID(str(s)) for s in school_ids))
    return perms.scope_from_assignment(scope_type, school_ids)


def _requested_scope(scope_type: str, school_ids: list[uuid.UUID]) -> Scope:
    if scope_type not in SCOPE_TYPES:
        raise ValidationFailed("Unknown scope", code="access.scope_invalid")
    if scope_type == "children":
        raise ValidationFailed(
            "The children scope isn't available yet", code="access.scope_not_available"
        )
    if scope_type == "schools" and not school_ids:
        raise ValidationFailed("List at least one school", code="access.scope_invalid")
    return _reach(scope_type, [str(s) for s in school_ids])


async def assign(
    session: AsyncSession,
    grantor: Grantor,
    account_id: uuid.UUID,
    role_id: uuid.UUID,
    scope_type: str,
    school_ids: list[uuid.UUID] | None = None,
) -> RoleAssignment:
    grantor.need("access.assignment.manage")
    role = await _get_role(session, role_id)
    account = await session.get(UserAccount, account_id)
    if account is None:
        raise NotFound(code="identity.account_not_found")
    wanted = _requested_scope(scope_type, school_ids or [])
    if not grantor.system:
        if role.template_key == OWNER and OWNER not in grantor.perms.templates:
            raise Forbidden("Only an owner can make someone an owner", code="access.owner_only")
        if not grantor.perms.scope("access.assignment.manage").contains(wanted):
            raise Forbidden("That scope is wider than your own", code="access.scope_too_wide")
        role_codes = await _role_codes(session, role.id)
        _check_can_grant_codes(grantor, role_codes)
        _check_scope_per_code(grantor, role_codes, wanted)
    row = RoleAssignment(
        id=uuid7(),
        org_id=role.org_id,
        account_id=account.id,
        role_id=role.id,
        scope_type=scope_type,
        school_ids=[str(s) for s in school_ids or []],
        granted_by=grantor.account_id,
    )
    session.add(row)
    if role.mfa_required:
        account.mfa_required = True
    await session.flush()
    await perms.invalidate(session, role.org_id, [account.id])
    await emit(session, "access.assignment.created", {"assignment_id": str(row.id)})
    await _audit(
        session,
        grantor,
        "access.assignment.created",
        "account",
        account.id,
        {
            "assignment_id": str(row.id),
            "role_id": str(role.id),
            "template": role.template_key,
            "scope_type": scope_type,
            "school_ids": row.school_ids,
        },
    )
    return row


async def unassign(session: AsyncSession, grantor: Grantor, assignment_id: uuid.UUID) -> None:
    grantor.need("access.assignment.manage")
    row = await session.get(RoleAssignment, assignment_id)
    if row is None:
        raise NotFound(code="access.assignment_not_found")
    role = await _get_role(session, row.role_id)
    if not grantor.system:
        if role.template_key == OWNER and OWNER not in grantor.perms.templates:
            raise Forbidden("Only an owner can remove an owner", code="access.owner_only")
        current = _reach(row.scope_type, row.school_ids)
        if not grantor.perms.scope("access.assignment.manage").contains(current):
            raise Forbidden("That scope is wider than your own", code="access.scope_too_wide")
        role_codes = await _role_codes(session, role.id)
        _check_can_grant_codes(grantor, role_codes)
        _check_scope_per_code(grantor, role_codes, current)
    if role.template_key == OWNER:
        owners = (
            await session.execute(
                select(func.count())
                .select_from(RoleAssignment)
                .where(RoleAssignment.role_id == role.id)
            )
        ).scalar_one()
        if owners <= 1:
            raise Conflict("An organisation must keep at least one owner", code="access.last_owner")
    await session.delete(row)
    await session.flush()
    await perms.invalidate(session, row.org_id, [row.account_id])
    await emit(session, "access.assignment.removed", {"assignment_id": str(assignment_id)})
    await _audit(
        session,
        grantor,
        "access.assignment.removed",
        "account",
        row.account_id,
        {
            "assignment_id": str(assignment_id),
            "role_id": str(role.id),
            "template": role.template_key,
        },
    )


async def check_owner_target(
    session: AsyncSession, actor_perms: Effective, target_id: uuid.UUID
) -> Effective:
    """No one but an organisation owner may lock, disable or end an owner's account."""
    target = await perms.compute(session, target_id)
    if OWNER in target.templates and OWNER not in actor_perms.templates:
        raise Forbidden("Only an owner can change an owner's account", code="access.owner_only")
    return target


async def check_can_act_on(
    session: AsyncSession, actor_perms: Effective, target_id: uuid.UUID
) -> None:
    """Locking or disabling someone needs everything they hold, as far as they hold it, so
    a lower role can't lock out a higher one. Codes someone holds only over their own
    records (a parent's, a pupil's) give no power over others and don't count."""
    target = await check_owner_target(session, actor_perms, target_id)
    wider = sorted(
        code
        for code, scope in target.codes.items()
        if (scope.org or scope.schools or scope.sections)
        and not (actor_perms.has(code) and actor_perms.scope(code).contains(scope))
    )
    if wider:
        raise Forbidden(
            "This person holds access you don't have, so you can't change their account",
            code="access.target_outranks",
            details={"codes": wider},
        )


async def upgrade_templates(session: AsyncSession) -> int:
    """Give each organisation's template roles the codes added since their version. Runs at
    start-up after the permission sync; returns how many roles changed."""
    known = await _known_codes(session)
    orgs = (await session.execute(text("SELECT org_id FROM tenant_route"))).scalars().all()
    changed = 0
    for org_id in orgs:
        await session.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)})
        roles = (
            (
                await session.execute(
                    select(Role).where(
                        Role.template_key.is_not(None), Role.template_version < CURRENT_VERSION
                    )
                )
            )
            .scalars()
            .all()
        )
        present = set(
            (await session.execute(select(Role.template_key).where(Role.template_key.is_not(None))))
            .scalars()
            .all()
        )
        oldest = min((r.template_version for r in roles), default=CURRENT_VERSION)
        missing = {t.key for t in TEMPLATES if t.since > oldest and t.key not in present}
        if missing:  # templates added after this organisation was set up
            await seed_templates(session, org_id, missing)
            changed += len(missing)
        for role in roles:
            if role.template_key not in {t.key for t in TEMPLATES}:
                continue
            have = await _role_codes(session, role.id)
            for code in codes_for(role.template_key, role.template_version):
                if code in known and code not in have:
                    session.add(RolePermission(role_id=role.id, code=code, org_id=org_id))
            role.template_version = CURRENT_VERSION
            changed += 1
            await session.flush()
            await perms.invalidate(session, org_id, await _holders(session, role.id))
    await session.execute(text("SELECT set_config('app.org_id', '', true)"))
    return changed
