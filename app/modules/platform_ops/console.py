"""The SkoolHaus team's console: onboard an organisation with its schools and first owner,
add schools, switch modules, pause, reopen and offboard. Only operators reach this; no
school role can. Every action is written twice: to the team's own activity log, and to the
organisation's own audit log, so the school can see what SkoolHaus did and when."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.context import request_meta
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.core.modules.models import SchoolModule
from app.core.modules.registry import ModuleRegistry
from app.modules.audit.writer import audit
from app.modules.platform import service as platform
from app.modules.platform.models import Organisation, School
from app.modules.platform_ops.models import OpsEvent, PlatformOperator, PlatformTenant

STATUSES = ("active", "suspended", "offboarded")


async def record(
    db: AsyncSession,
    op: PlatformOperator,
    action: str,
    *,
    org_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    details: dict[str, Any] | None = None,
    in_org_log: bool = True,
) -> None:
    """The team's activity log, and (for a change to an organisation) its own audit log."""
    meta = request_meta()
    db.add(
        OpsEvent(
            operator_id=op.id,
            action=action,
            org_id=org_id,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            details={**(details or {}), "operator": op.email},
            ip=meta.ip,
            request_id=meta.request_id,
        )
    )
    await db.flush()
    if org_id is not None and in_org_log:
        await apply_tenant(db, org_id)
        with tenant_scope(TenantContext(org_id=org_id)):
            await audit(
                db,
                action,
                org_id=org_id,
                target_type=target_type,
                target_id=target_id,
                actor_account_id=op.id,
                actor_kind="operator",
                changes={**(details or {}), "operator": op.email},
            )


def tenant_out(t: PlatformTenant, schools: int | None = None) -> dict[str, Any]:
    return {
        "org_id": str(t.org_id),
        "name": t.name,
        "kind": t.kind,
        "status": t.status,
        "status_reason": t.status_reason,
        "status_changed_at": t.status_changed_at.isoformat() if t.status_changed_at else None,
        "owner_contact": t.owner_contact,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        **({"schools": schools} if schools is not None else {}),
    }


async def list_tenants(
    db: AsyncSession, status: str | None = None, q: str | None = None
) -> list[dict[str, Any]]:
    stmt = select(PlatformTenant).order_by(PlatformTenant.created_at.desc())
    if status:
        stmt = stmt.where(PlatformTenant.status == status)
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(
            func.lower(PlatformTenant.name["en"].astext).like(like)
            | func.lower(func.coalesce(PlatformTenant.owner_contact, "")).like(like)
        )
    return [tenant_out(t) for t in (await db.execute(stmt.limit(500))).scalars()]


async def _tenant(db: AsyncSession, org_id: uuid.UUID) -> PlatformTenant:
    await apply_tenant(db, None)
    t = await db.get(PlatformTenant, org_id)
    if t is None:
        raise NotFound(code="platform.organisation_not_found")
    return t


async def detail(db: AsyncSession, registry: ModuleRegistry, org_id: uuid.UUID) -> dict[str, Any]:
    from app.modules.access.models import Role, RoleAssignment
    from app.modules.access.templates import OWNER
    from app.modules.identity.models import LoginIdentity, Person, UserAccount

    t = await _tenant(db, org_id)
    await apply_tenant(db, org_id)
    org = await db.get(Organisation, org_id)
    schools = list((await db.execute(select(School).order_by(School.code))).scalars())
    on: dict[uuid.UUID, set[str]] = {}
    for sid, key, enabled in (
        await db.execute(
            select(SchoolModule.school_id, SchoolModule.module_key, SchoolModule.enabled)
        )
    ).all():
        if enabled:
            on.setdefault(sid, set()).add(key)
    owners = []
    for acct, person in (
        await db.execute(
            select(UserAccount, Person)
            .join(Person, Person.id == UserAccount.person_id)
            .join(RoleAssignment, RoleAssignment.account_id == UserAccount.id)
            .join(Role, Role.id == RoleAssignment.role_id)
            .where(Role.template_key == OWNER, RoleAssignment.valid_until.is_(None))
        )
    ).all():
        ids = (
            await db.execute(
                select(LoginIdentity.kind, LoginIdentity.identifier).where(
                    LoginIdentity.account_id == acct.id
                )
            )
        ).all()
        owners.append(
            {
                "account_id": str(acct.id),
                "name": " ".join(x for x in (person.first_name, person.last_name) if x),
                "status": acct.status,
                "logins": [{"kind": k, "identifier": i} for k, i in ids],
            }
        )
    switchable = sorted(k for k, m in registry.by_key.items() if m.kind == "switchable")
    out = tenant_out(t, len(schools))
    out.update(
        {
            "allow_support_access": bool(org.allow_support_access) if org else None,
            "switchable_modules": switchable,
            "schools": [
                {
                    "id": str(s.id),
                    "name": s.name,
                    "code": s.code,
                    "udise_code": s.udise_code,
                    "modules": sorted(on.get(s.id, set())),
                }
                for s in schools
            ],
            "owners": owners,
        }
    )
    await apply_tenant(db, None)
    return out


@dataclass(frozen=True)
class NewSchool:
    name: str
    code: str
    udise_code: str | None = None


@dataclass(frozen=True)
class Onboarding:
    name: str
    kind: str
    schools: list[NewSchool]
    owner_first_name: str
    owner_last_name: str | None
    owner_email: str | None
    owner_phone: str | None
    modules: list[str] = field(default_factory=list)


def _check_modules(registry: ModuleRegistry, keys: list[str]) -> list[str]:
    bad = [k for k in keys if (m := registry.by_key.get(k)) is None or m.kind != "switchable"]
    if bad:
        raise ValidationFailed(
            "These aren't modules that can be switched: " + ", ".join(bad), code="module.unknown"
        )
    return sorted(set(keys))


async def onboard(
    db: AsyncSession, registry: ModuleRegistry, op: PlatformOperator, req: Onboarding
) -> dict[str, Any]:
    from app.modules.access.bootstrap import bootstrap_organisation
    from app.modules.identity.accounts import NewAccount

    if not req.schools:
        raise ValidationFailed("Add at least one school", code="ops.no_school")
    if len({s.code.upper() for s in req.schools}) != len(req.schools):
        raise ValidationFailed("Each school needs its own code", code="platform.school_code_taken")
    if not (req.owner_email or req.owner_phone):
        raise ValidationFailed("Give the owner's email or phone", code="ops.owner_contact")
    modules = _check_modules(registry, req.modules)
    org = await platform.create_organisation(db, req.name, req.kind)
    made = []
    for s in req.schools:
        school = await platform.create_school(db, org.id, s.name, s.code.upper(), s.udise_code)
        made.append(school)
        for key in modules:
            await platform.set_module(db, registry, org.id, school.id, key, True)
    owner, _challenge = await bootstrap_organisation(
        db,
        org.id,
        NewAccount(
            req.owner_first_name,
            "staff",
            last_name=req.owner_last_name,
            email=req.owner_email,
            phone=req.owner_phone,
        ),
    )
    await apply_tenant(db, None)
    contact = req.owner_email or req.owner_phone
    db.add(
        PlatformTenant(
            org_id=org.id,
            name=org.name,
            kind=org.kind,
            status="active",
            owner_contact=contact,
            onboarded_by=op.id,
        )
    )
    await db.flush()
    await record(
        db,
        op,
        "platform.organisation.onboarded",
        org_id=org.id,
        target_type="organisation",
        target_id=org.id,
        details={
            "name": req.name,
            "schools": [{"name": s.name, "code": s.code.upper()} for s in req.schools],
            "modules": modules,
            "owner": contact,
            "owner_account_id": str(owner.id),
        },
    )
    await apply_tenant(db, None)
    return {"org_id": str(org.id), "schools": [str(s.id) for s in made]}


async def add_school(
    db: AsyncSession,
    registry: ModuleRegistry,
    op: PlatformOperator,
    org_id: uuid.UUID,
    s: NewSchool,
    modules: list[str],
) -> dict[str, Any]:
    t = await _tenant(db, org_id)
    if t.status == "offboarded":
        raise Conflict("This organisation has been offboarded", code="ops.offboarded")
    keys = _check_modules(registry, modules)
    await apply_tenant(db, org_id)
    if (await db.execute(select(School.id).where(School.code == s.code.upper()))).first():
        raise Conflict("A school with this code already exists", code="platform.school_code_taken")
    school = await platform.create_school(db, org_id, s.name, s.code.upper(), s.udise_code)
    if t.kind == "single_school":
        org = await db.get(Organisation, org_id)
        if org is not None:
            org.kind = "trust"
        t.kind = "trust"
    for key in keys:
        await platform.set_module(db, registry, org_id, school.id, key, True)
    await record(
        db,
        op,
        "platform.school.created",
        org_id=org_id,
        target_type="school",
        target_id=school.id,
        details={"name": s.name, "code": s.code.upper(), "modules": keys},
    )
    await apply_tenant(db, None)
    return {"school_id": str(school.id)}


async def switch_module(
    db: AsyncSession,
    registry: ModuleRegistry,
    op: PlatformOperator,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    key: str,
    enabled: bool,
) -> dict[str, Any]:
    t = await _tenant(db, org_id)
    if t.status == "offboarded":
        raise Conflict("This organisation has been offboarded", code="ops.offboarded")
    await apply_tenant(db, org_id)
    if await db.get(School, school_id) is None:
        raise NotFound(code="record.not_found")
    row = await platform.set_module(db, registry, org_id, school_id, key, enabled)
    await record(
        db,
        op,
        f"platform.module.{'enabled' if enabled else 'disabled'}",
        org_id=org_id,
        target_type="school",
        target_id=school_id,
        details={"module": key},
    )
    await apply_tenant(db, None)
    return {"school_id": str(school_id), "module": key, "enabled": row.enabled}


# Pausing, reopening and offboarding ---------------------------------------------------

MOVES = {
    "suspend": ("active", "suspended"),
    "reactivate": ("suspended", "active"),
    "offboard": ("suspended", "offboarded"),
}


async def change_status(
    db: AsyncSession,
    op: PlatformOperator,
    org_id: uuid.UUID,
    move: str,
    reason: str,
    confirm_name: str | None = None,
) -> dict[str, Any]:
    from app.modules.identity.sessions import revoke_all_for_org

    reason = reason.strip()
    if len(reason) < 10:
        raise ValidationFailed("Give a reason of at least 10 characters", code="ops.reason_short")
    t = await _tenant(db, org_id)
    want_from, to = MOVES[move]
    if move == "offboard" and t.status == "active":
        raise Conflict("Pause the organisation first, then offboard it", code="ops.suspend_first")
    if t.status != want_from:
        raise Conflict(f"This organisation is {t.status}", code="ops.status_conflict")
    if move == "offboard":
        name = (t.name or {}).get("en", "")
        if (confirm_name or "").strip().lower() != name.strip().lower():
            raise ValidationFailed(
                "Type the organisation's name exactly to offboard it", code="ops.confirm_name"
            )
    await apply_tenant(db, org_id)
    org = await db.get(Organisation, org_id)
    if org is None:
        raise NotFound(code="platform.organisation_not_found")
    before = org.status
    org.status = to
    signed_out = 0
    if to != "active":
        signed_out = await revoke_all_for_org(db, org_id, f"organisation_{to}")
    await db.flush()
    await apply_tenant(db, None)
    t.status = to
    t.status_reason = reason
    t.status_changed_at = datetime.now(UTC)
    t.status_changed_by = op.id
    await db.flush()
    await record(
        db,
        op,
        f"platform.organisation.{to if to != 'active' else 'reactivated'}",
        org_id=org_id,
        target_type="organisation",
        target_id=org_id,
        details={"before": before, "after": to, "reason": reason, "signed_out": signed_out},
    )
    await apply_tenant(db, None)
    return {**tenant_out(t), "signed_out": signed_out}


async def resend_owner_invite(
    db: AsyncSession, op: PlatformOperator, org_id: uuid.UUID, account_id: uuid.UUID
) -> dict[str, Any]:
    from app.modules.access.models import Role, RoleAssignment
    from app.modules.access.templates import OWNER
    from app.modules.identity.invites import send_invite
    from app.modules.identity.models import UserAccount

    t = await _tenant(db, org_id)
    if t.status != "active":
        raise Conflict(f"This organisation is {t.status}", code="ops.status_conflict")
    await apply_tenant(db, org_id)
    owner = (
        await db.execute(
            select(UserAccount)
            .join(RoleAssignment, RoleAssignment.account_id == UserAccount.id)
            .join(Role, Role.id == RoleAssignment.role_id)
            .where(UserAccount.id == account_id, Role.template_key == OWNER)
        )
    ).scalar_one_or_none()
    if owner is None:
        raise NotFound(code="identity.account_not_found")
    if owner.status != "invited":
        raise Conflict("This owner has already signed in", code="ops.owner_active")
    with tenant_scope(TenantContext(org_id=org_id)):
        await send_invite(db, owner)
    await record(
        db,
        op,
        "identity.owner.invite_resent",
        org_id=org_id,
        target_type="account",
        target_id=owner.id,
    )
    await apply_tenant(db, None)
    return {"ok": True}


async def events(
    db: AsyncSession, org_id: uuid.UUID | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    await apply_tenant(db, None)
    stmt = (
        select(OpsEvent, PlatformOperator.email)
        .join(PlatformOperator, PlatformOperator.id == OpsEvent.operator_id)
        .order_by(OpsEvent.at.desc())
        .limit(min(max(limit, 1), 500))
    )
    if org_id is not None:
        stmt = stmt.where(OpsEvent.org_id == org_id)
    return [
        {
            "id": str(e.id),
            "at": e.at.isoformat(),
            "operator": email,
            "action": e.action,
            "org_id": str(e.org_id) if e.org_id else None,
            "target_type": e.target_type,
            "target_id": e.target_id,
            "details": e.details,
            "ip": e.ip,
        }
        for e, email in (await db.execute(stmt)).all()
    ]


async def security_log(
    db: AsyncSession,
    *,
    kind: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Sign-in events that belong to no organisation (unknown identifiers, operator sign-ins),
    newest first. People appear only as keyed hashes. The app role can't read the table
    itself; security_log_page() hands out one page at a time."""
    import base64

    from sqlalchemy import text

    before_at: datetime | None = None
    before_id: uuid.UUID | None = None
    if cursor:
        try:
            at_raw, id_raw = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
            before_at, before_id = datetime.fromisoformat(at_raw), uuid.UUID(id_raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValidationFailed("cursor is not valid") from exc
    n = min(max(limit, 1), 500)
    rows = (
        (
            await db.execute(
                text(
                    "SELECT * FROM security_log_page(CAST(:at AS timestamptz), "
                    "CAST(:id AS uuid), :kind, CAST(:since AS timestamptz), "
                    "CAST(:until AS timestamptz), :n)"
                ),
                {
                    "at": before_at,
                    "id": str(before_id) if before_id else None,
                    "kind": kind or None,
                    "since": since,
                    "until": until,
                    "n": n + 1,
                },
            )
        )
        .mappings()
        .all()
    )
    items = [
        {
            "id": str(r["id"]),
            "at": r["occurred_at"].isoformat(),
            "kind": r["kind"],
            "subject_hash": r["subject_hash"],
            "ip": r["ip"],
            "user_agent": r["user_agent"],
            "request_id": r["request_id"],
            "detail": r["detail"],
        }
        for r in rows[:n]
    ]
    nxt = None
    if len(rows) > n:
        last = rows[n - 1]
        nxt = base64.urlsafe_b64encode(
            f"{last['occurred_at'].isoformat()}|{last['id']}".encode()
        ).decode()
    return {"items": items, "next_cursor": nxt}
