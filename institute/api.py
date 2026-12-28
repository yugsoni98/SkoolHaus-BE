"""
Institute API — Modules, Sub-modules, Roles, Permissions, Institutes.
All endpoints async. Permissions use the join table. Modules use the
institute_modules join table (no more comma-string module_ids).
"""

import base64
import traceback
from pathlib import Path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.database import get_db
from core.decorators import authenticate_request
from institute.models import (
    Modules, SubModules, InstituteModule, Role,
    RoleSubModulePermission, Institute
)
from institute.schemas import (
    AddInstituteSchema, AddModuleSchema, AddSubModuleSchema,
    AddRoleSchema, GetRolePermissionRequest,
)
from users.models import Users

institute_router = APIRouter()


# ──────────────────────────────────────────────────────────────────────────────
# Modules
# ──────────────────────────────────────────────────────────────────────────────

@institute_router.post("/add_module")
@authenticate_request
async def add_module(request: Request, module: AddModuleSchema, db: Session = Depends(get_db), current_user=None):
    """Create or update a system module."""
    try:
        if module.id:
            existing = db.query(Modules).filter(Modules.id == module.id).first()
            if not existing:
                return JSONResponse(status_code=404, content={"message": "Module not found"})
            existing.name = module.name
            db.commit()
            return JSONResponse(status_code=200, content={"message": "Module updated successfully"})
        db.add(Modules(name=module.name))
        db.commit()
        return JSONResponse(status_code=201, content={"message": "Module added successfully"})
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"message": "Failed to add module", "error": str(e)})


@institute_router.get("/get_modules")
@authenticate_request
async def get_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    """List all system modules."""
    try:
        modules = db.query(Modules).all()
        return JSONResponse(status_code=200, content={
            "modules": [{"id": m.id, "name": m.name} for m in modules],
            "message": "Modules retrieved successfully"
        })
    except Exception as e:
        return JSONResponse(status_code=500, content={"message": str(e)})


# ──────────────────────────────────────────────────────────────────────────────
# Sub-modules
# ──────────────────────────────────────────────────────────────────────────────

@institute_router.post("/add_sub_module")
@authenticate_request
async def add_sub_module(request: Request, sub_module: AddSubModuleSchema, db: Session = Depends(get_db), current_user=None):
    """Create or update a sub-module."""
    try:
        if not db.query(Modules).filter(Modules.id == sub_module.module_id).first():
            return JSONResponse(status_code=400, content={"message": "Module does not exist"})
        if sub_module.id:
            existing = db.query(SubModules).filter(SubModules.id == sub_module.id).first()
            if not existing:
                return JSONResponse(status_code=404, content={"message": "Sub-module not found"})
            existing.name = sub_module.name
            existing.module_id = sub_module.module_id
            db.commit()
            return JSONResponse(status_code=200, content={"message": "Sub-module updated successfully"})
        db.add(SubModules(name=sub_module.name, module_id=sub_module.module_id))
        db.commit()
        return JSONResponse(status_code=201, content={"message": "Sub-module added successfully"})
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"message": str(e)})


@institute_router.get("/get_sub_modules")
@authenticate_request
async def get_sub_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    """List all sub-modules with their parent module name."""
    try:
        sub_modules = db.query(SubModules).all()
        module_ids = list({sm.module_id for sm in sub_modules})
        module_dict = {m.id: m.name for m in db.query(Modules).filter(Modules.id.in_(module_ids)).all()}
        return JSONResponse(status_code=200, content={
            "sub_modules": [
                {"id": sm.id, "module_id": sm.module_id,
                 "name": sm.name, "module_name": module_dict.get(sm.module_id)}
                for sm in sub_modules
            ],
            "message": "Sub-modules retrieved successfully"
        })
    except Exception as e:
        return JSONResponse(status_code=500, content={"message": str(e)})


# ──────────────────────────────────────────────────────────────────────────────
# Roles
# ──────────────────────────────────────────────────────────────────────────────

@institute_router.post("/add_role")
@authenticate_request
async def add_role(request: Request, role: AddRoleSchema, db: Session = Depends(get_db), current_user=None):
    """Create or update a role with its sub-module permissions."""
    try:
        # Get allowed module IDs for this institute via join table
        allowed_module_ids: set[int] = {
            r.module_id for r in db.query(InstituteModule.module_id).filter(
                InstituteModule.institute_id == current_user.institute_id
            ).all()
        }

        for perm in (role.permission or []):
            if perm.module_id not in allowed_module_ids and current_user.institute_id != 0:
                return JSONResponse(status_code=400, content={
                    "message": f"Module ID {perm.module_id} is not enabled for this institute"
                })

        if role.id:
            existing = db.query(Role).filter(Role.id == role.id).first()
            if not existing:
                return JSONResponse(status_code=404, content={"message": "Role not found"})
            if role.status == 0:
                db.query(RoleSubModulePermission).filter(
                    RoleSubModulePermission.role_id == existing.id,
                    RoleSubModulePermission.institute_id == current_user.institute_id,
                ).delete(synchronize_session=False)
                existing.status = 0
                db.add(existing)
                db.commit()
                return JSONResponse(status_code=200, content={"message": "Role deleted successfully"})
            existing.name = role.name
            existing.description = role.description
            existing.status = role.status
            existing.updated_by = current_user.id
            db.add(existing)
            existing.add_permissions(db, role.permission or [], current_user)
            return JSONResponse(status_code=200, content={"message": "Role updated successfully"})

        new_role = Role(
            name=role.name,
            description=role.description,
            status=1,
            institute_id=current_user.institute_id,
            created_by=current_user.id,
            updated_by=current_user.id,
        )
        db.add(new_role)
        db.flush()
        db.refresh(new_role)
        new_role.add_permissions(db, role.permission or [], current_user)
        return JSONResponse(status_code=201, content={"message": "Role added successfully"})

    except Exception as e:
        print(traceback.format_exc())
        db.rollback()
        return JSONResponse(status_code=500, content={"message": str(e)})


@institute_router.get("/get_roles")
@authenticate_request
async def get_roles(request: Request, db: Session = Depends(get_db), current_user=None):
    """List roles visible to the current user's institute."""
    try:
        if current_user.institute_id == 0:
            roles_q = db.query(Role).filter(Role.status == 1, Role.institute_id == 0)
        else:
            roles_q = db.query(Role).filter(
                Role.status == 1,
                Role.institute_id.in_([0, current_user.institute_id]),
                Role.id != 1,  # exclude Super Admin
            )
        roles = roles_q.order_by(Role.institute_id, Role.id).all()
        if not roles:
            return JSONResponse(status_code=404, content={"message": "No roles found"})

        role_ids = [r.id for r in roles]
        user_counts = dict(
            db.query(Users.role, func.count(Users.id))
            .filter(Users.institute_id.in_([current_user.institute_id, 0]), Users.status == 1)
            .group_by(Users.role).all()
        )
        perm_counts = dict(
            db.query(RoleSubModulePermission.role_id, func.count(RoleSubModulePermission.id))
            .filter(
                RoleSubModulePermission.role_id.in_(role_ids),
                RoleSubModulePermission.institute_id == current_user.institute_id,
            )
            .group_by(RoleSubModulePermission.role_id).all()
        )

        return JSONResponse(status_code=200, content={
            "roles": [
                {
                    "id": r.id, "name": r.name, "description": r.description,
                    "institute_id": r.institute_id, "system_role": r.institute_id == 0,
                    "permission_count": perm_counts.get(r.id, 0),
                    "user_count": user_counts.get(r.id, 0), "status": r.status,
                }
                for r in roles
            ],
            "message": "Roles retrieved successfully"
        })
    except Exception as e:
        return JSONResponse(status_code=500, content={"message": str(e)})


@institute_router.post("/get_role_permissions")
@authenticate_request
async def get_role_permissions(
    request: Request, role_permission: GetRolePermissionRequest,
    db: Session = Depends(get_db), current_user=None,
):
    """
    Full module/sub-module tree for the institute, with selected=True
    for sub-modules the given role has permission for.
    """
    try:
        # Fetch enabled module IDs via join table
        if current_user.institute_id == 0:
            allowed_module_ids = [m.id for m in db.query(Modules.id).all()]
        else:
            allowed_module_ids = [
                r.module_id for r in db.query(InstituteModule.module_id).filter(
                    InstituteModule.institute_id == current_user.institute_id
                ).all()
            ]

        allowed_modules = db.query(Modules).filter(Modules.id.in_(allowed_module_ids)).all()
        allowed_sub_modules = db.query(SubModules).filter(SubModules.module_id.in_(allowed_module_ids)).all()

        module_subs: dict = {}
        for sm in allowed_sub_modules:
            module_subs.setdefault(sm.module_id, []).append(sm)

        granted_sm_ids = {
            row.sub_module_id for row in db.query(RoleSubModulePermission).filter(
                RoleSubModulePermission.role_id == role_permission.role_id,
                RoleSubModulePermission.institute_id == current_user.institute_id,
            ).all()
        }

        return JSONResponse(status_code=200, content={
            "all_modules": [
                {
                    "module_id": mod.id, "module_name": mod.name,
                    "sub_modules": [
                        {"id": sm.id, "name": sm.name, "selected": sm.id in granted_sm_ids}
                        for sm in module_subs.get(mod.id, [])
                    ],
                }
                for mod in allowed_modules
            ],
            "message": "Role permissions retrieved successfully"
        })
    except Exception as e:
        return JSONResponse(status_code=500, content={"message": str(e)})


# ──────────────────────────────────────────────────────────────────────────────
# Institutes
# ──────────────────────────────────────────────────────────────────────────────

@institute_router.post("/add_institute")
@authenticate_request
async def add_institute(request: Request, institute: AddInstituteSchema, db: Session = Depends(get_db), current_user=None):
    """
    Register a new institute.
    - Validates module_ids are real module records.
    - Saves enabled modules in institute_modules join table.
    - Auto-creates an Admin user (password: admin123, login_flag=0).
    - Sets up full Admin role permissions for the enabled modules.
    """
    try:
        # Validate all provided module IDs exist
        module_ids = institute.module_ids
        valid_modules = db.query(Modules.id).filter(Modules.id.in_(module_ids)).all()
        valid_module_ids = {m.id for m in valid_modules}
        invalid = set(module_ids) - valid_module_ids
        if invalid:
            return JSONResponse(status_code=400, content={
                "message": f"Invalid module IDs: {sorted(invalid)}"
            })

        new_institute = Institute(
            name=institute.name,
            address=institute.address,
            phone_number=institute.phone_number,
            email=institute.email,
            type=institute.type,
            prefix=institute.prefix,
            website=institute.website,
            established_year=institute.established_year,
            status=1,
            created_by=current_user.id,
            updated_by=current_user.id,
        )

        # Handle logo upload
        if institute.logo:
            try:
                logo_bytes = base64.b64decode(institute.logo)
                logo_name = f"{new_institute.name.replace(' ', '_').lower()}_logo.png"
                output_path = Path("institute_logos") / logo_name
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with open(output_path, "wb") as f:
                    f.write(logo_bytes)
                new_institute.logo = str(output_path)
            except Exception:
                pass  # Skip invalid base64

        db.add(new_institute)
        db.flush()
        db.refresh(new_institute)

        # Save enabled modules in join table
        new_institute.set_modules(db, list(valid_module_ids))

        # Auto-create admin user
        admin_user = new_institute.create_admin(db)
        if not admin_user:
            db.rollback()
            return JSONResponse(status_code=500, content={"message": "Failed to create admin user"})

        # Setup admin permissions
        perm_rows = new_institute.setup_role_permission(db, list(valid_module_ids))
        for row in perm_rows:
            row.created_by = current_user.id
            row.updated_by = current_user.id

        db.commit()
        return JSONResponse(status_code=201, content={"message": "Institute added successfully"})

    except Exception as e:
        db.rollback()
        print(traceback.format_exc())
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@institute_router.get("/get_institutes")
@authenticate_request
async def get_institutes(request: Request, db: Session = Depends(get_db), current_user=None):
    """List all institutes with their enabled modules and logos as base64."""
    try:
        institutes = db.query(Institute).filter(Institute.status == 1).all()
        inst_ids = [i.id for i in institutes]

        # Batch-fetch all enabled modules for all institutes in one query
        institute_module_rows = db.query(InstituteModule).filter(
            InstituteModule.institute_id.in_(inst_ids)
        ).all()
        inst_module_map: dict = {}
        for row in institute_module_rows:
            inst_module_map.setdefault(row.institute_id, []).append(row.module_id)

        all_user_ids = ({i.created_by for i in institutes if i.created_by} |
                        {i.updated_by for i in institutes if i.updated_by})
        user_name_map = {
            u.id: f"{u.first_name or ''} {u.last_name or ''}".strip()
            for u in db.query(Users).filter(Users.id.in_(all_user_ids)).all()
        }

        data = []
        for inst in institutes:
            logo_b64 = None
            if inst.logo and Path(inst.logo).exists():
                with open(inst.logo, "rb") as f:
                    logo_b64 = base64.b64encode(f.read()).decode("utf-8")
            data.append({
                "id": inst.id, "name": inst.name, "logo": logo_b64,
                "address": inst.address, "phone_number": inst.phone_number,
                "email": inst.email, "type": inst.type, "prefix": inst.prefix,
                "website": inst.website, "established_year": inst.established_year,
                "status": inst.status,
                "modules": inst_module_map.get(inst.id, []),   # list of module IDs
                "created_at": str(inst.created_at), "updated_at": str(inst.updated_at),
                "created_by": inst.created_by, "updated_by": inst.updated_by,
                "created_by_name": user_name_map.get(inst.created_by, ""),
                "updated_by_name": user_name_map.get(inst.updated_by, ""),
            })
        return JSONResponse(status_code=200, content={"message": "Institutes retrieved successfully", "data": data})
    except Exception as e:
        return JSONResponse(status_code=500, content={"message": str(e)})


@institute_router.get("/get_institute_modules")
@authenticate_request
async def get_institute_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    """Return the module/sub-module tree enabled for the current user's institute."""
    module_ids = [
        r.module_id for r in db.query(InstituteModule.module_id).filter(
            InstituteModule.institute_id == current_user.institute_id
        ).all()
    ]
    if not module_ids:
        return JSONResponse(status_code=404, content={"message": "No modules found for this institute"})

    modules = db.query(Modules).filter(Modules.id.in_(module_ids)).all()
    sub_modules = db.query(SubModules).filter(SubModules.module_id.in_(module_ids)).all()
    sub_map: dict = {}
    for sm in sub_modules:
        sub_map.setdefault(sm.module_id, []).append({"id": sm.id, "name": sm.name})

    return JSONResponse(status_code=200, content={
        "message": "Modules retrieved successfully",
        "data": [{"id": m.id, "name": m.name, "sub_modules": sub_map.get(m.id, [])} for m in modules]
    })