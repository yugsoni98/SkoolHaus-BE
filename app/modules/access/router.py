"""/api/v1/access: permissions, roles and assignments."""

import uuid

from fastapi import APIRouter
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.access import service
from app.modules.access.actor import CurrentActor, require
from app.modules.access.models import Permission, Role, RoleAssignment, RolePermission
from app.modules.access.schemas import (
    AssignmentIn,
    AssignmentOut,
    PermissionOut,
    RoleIn,
    RoleOut,
    RolePatch,
)
from app.modules.identity.schemas import OkOut

router = APIRouter()


async def _role_out(db: TenantDB, role: Role) -> RoleOut:
    codes = (
        (await db.execute(select(RolePermission.code).where(RolePermission.role_id == role.id)))
        .scalars()
        .all()
    )
    return RoleOut(
        id=role.id,
        name=role.name,
        template_key=role.template_key,
        system=role.system,
        mfa_required=role.mfa_required,
        codes=sorted(codes),
    )


@router.get(
    "/permissions", response_model=list[PermissionOut], dependencies=[require("access.role.read")]
)
async def list_permissions(db: TenantDB) -> list[PermissionOut]:
    rows = (await db.execute(select(Permission).order_by(Permission.code))).scalars().all()
    return [
        PermissionOut(
            code=p.code, module_key=p.module_key, description=p.description, sensitive=p.sensitive
        )
        for p in rows
    ]


@router.get("/roles", response_model=list[RoleOut], dependencies=[require("access.role.read")])
async def list_roles(db: TenantDB) -> list[RoleOut]:
    roles = (await db.execute(select(Role).order_by(Role.created_at))).scalars().all()
    return [await _role_out(db, r) for r in roles]


@router.post(
    "/roles", response_model=RoleOut, status_code=201, dependencies=[require("access.role.manage")]
)
async def create_role(body: RoleIn, actor: CurrentActor, db: TenantDB) -> RoleOut:
    role = await service.create_role(
        db, actor.grantor(), body.name, set(body.codes), body.mfa_required
    )
    return await _role_out(db, role)


@router.patch(
    "/roles/{role_id}", response_model=RoleOut, dependencies=[require("access.role.manage")]
)
async def update_role(
    role_id: uuid.UUID, body: RolePatch, actor: CurrentActor, db: TenantDB
) -> RoleOut:
    role = await service.update_role(
        db, actor.grantor(), role_id, body.name, set(body.codes) if body.codes is not None else None
    )
    return await _role_out(db, role)


@router.delete(
    "/roles/{role_id}", response_model=OkOut, dependencies=[require("access.role.manage")]
)
async def delete_role(role_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> OkOut:
    await service.delete_role(db, actor.grantor(), role_id)
    return OkOut()


@router.get(
    "/assignments",
    response_model=list[AssignmentOut],
    dependencies=[require("access.assignment.read")],
)
async def list_assignments(
    actor: CurrentActor, db: TenantDB, account_id: uuid.UUID | None = None
) -> list[AssignmentOut]:
    stmt = select(RoleAssignment).order_by(RoleAssignment.created_at)
    if account_id:
        stmt = stmt.where(RoleAssignment.account_id == account_id)
    scope = actor.scope_for("access.assignment.read")
    rows = (await db.execute(stmt)).scalars().all()
    visible = [
        r
        for r in rows
        if scope.org
        or (r.scope_type == "schools" and {uuid.UUID(s) for s in r.school_ids} & scope.schools)
    ]
    return [AssignmentOut.model_validate(r) for r in visible]


@router.post(
    "/assignments",
    response_model=AssignmentOut,
    status_code=201,
    dependencies=[require("access.assignment.manage")],
)
async def create_assignment(body: AssignmentIn, actor: CurrentActor, db: TenantDB) -> AssignmentOut:
    row = await service.assign(
        db, actor.grantor(), body.account_id, body.role_id, body.scope_type, body.school_ids
    )
    return AssignmentOut.model_validate(row)


@router.delete(
    "/assignments/{assignment_id}",
    response_model=OkOut,
    dependencies=[require("access.assignment.manage")],
)
async def delete_assignment(assignment_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> OkOut:
    if await db.get(RoleAssignment, assignment_id) is None:
        raise NotFound(code="access.assignment_not_found")
    await service.unassign(db, actor.grantor(), assignment_id)
    return OkOut()
