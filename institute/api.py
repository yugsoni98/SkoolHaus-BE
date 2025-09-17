import base64
import datetime
from pathlib import Path
import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session
from institute.models import Modules, RolePermission, SubModules, Role, Institute
from institute.schemas import AddInstituteSchema, AddModuleSchema, AddSubModuleSchema, AddRoleSchema, AddRolePermissionSchema, GetRolePermissionRequest
from institute.db import get_db
from core.decorators import authenticate_request
from users.models import Users

institute_router = APIRouter()
@institute_router.post("/add_module")
@authenticate_request
def add_module(request: Request, module: AddModuleSchema, db: Session = Depends(get_db), current_user=None):
    try:
        if module.id:
            existing_module = db.query(Modules).filter(Modules.id == module.id).first()
            if not existing_module:
                return JSONResponse(
                    status_code=404,
                    content={"message": "Module not found"}
                )
            existing_module.name = module.name
            db.commit()
            db.refresh(existing_module)
            return JSONResponse(
                status_code=200,
                content={"message": "Module updated successfully"}
            )
        new_module = Modules(**module.model_dump())
        db.add(new_module)
        db.commit()
        db.refresh(new_module)
        return JSONResponse(
            status_code=201,
            content={"message": "Module added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to add module", "error": str(e)}
        )

@institute_router.get("/get_modules")
@authenticate_request
async def get_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        modules = db.query(Modules)
        if not modules:
            return JSONResponse(
                status_code=404,
                content={"message": "No modules found"}
            )
        all_data = []
        for module in modules:

            all_data.append({
                "id": module.id,
                "name": module.name
            })
        return JSONResponse(
            status_code=200,
            content={"modules": all_data, "message": "Modules retrieved successfully"}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve modules", "error": str(e)}
        )

@institute_router.post("/add_sub_module")
@authenticate_request
def add_sub_module(request: Request, sub_module: AddSubModuleSchema, db: Session = Depends(get_db), current_user=None):
    try:
        if sub_module.id:
            existing_sub_module = db.query(SubModules).filter(SubModules.id == sub_module.id).first()
            if not existing_sub_module:
                return JSONResponse(
                    status_code=404,
                    content={"message": "Sub-module not found"}
                )
            if not db.query(Modules).filter(Modules.id == sub_module.module_id).first():
                return JSONResponse(
                    status_code=400,
                    content={"message": "Invalid Module", "error": "Module with given ID does not exist"}
                )
            existing_sub_module.name = sub_module.name
            existing_sub_module.module_id = sub_module.module_id
            db.commit()
            db.refresh(existing_sub_module)
            return JSONResponse(
                status_code=200,
                content={"message": "Sub-module updated successfully"}
            )
        module_id = sub_module.module_id
        if not db.query(Modules).filter(Modules.id == module_id).first():
            return JSONResponse(
                status_code=400,
                content={"message": "Invalid Module", "error": "Module with given ID does not exist"}
            )
        new_sub_module = SubModules(**sub_module.model_dump())
        db.add(new_sub_module)
        db.commit()
        db.refresh(new_sub_module)
        return JSONResponse(
            status_code=201,
            content={"message": "Sub-module added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to add sub-module", "error": str(e)}
        )

@institute_router.get("/get_sub_modules")
@authenticate_request
async def get_sub_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        sub_modules = db.query(SubModules)
        if not sub_modules:
            return JSONResponse(
                status_code=404,
                content={"message": "No sub-modules found"}
            )
        all_data = []
        moduleIDs = sub_modules.with_entities(SubModules.module_id).distinct().all()
        moduleIDs = [module_id[0] for module_id in moduleIDs]
        modules = db.query(Modules).filter(Modules.id.in_(moduleIDs)).all()
        module_dict = {module.id: module.name for module in modules}
        for sub_module in sub_modules:
            all_data.append({
                "id": sub_module.id,
                "module_id": sub_module.module_id,
                "name": sub_module.name,
                "module_name": module_dict.get(sub_module.module_id)
            })
        return JSONResponse(
            status_code=200,
            content={"sub_modules": all_data, "message": "Sub-modules retrieved successfully"}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve sub-modules", "error": str(e)}
        )
    

@institute_router.post("/add_role")
@authenticate_request
def add_role(request: Request, role: AddRoleSchema, db: Session = Depends(get_db), current_user=None):
    try:
        all_module_ids = [mod.module_id for mod in role.permission] if role.permission else []
        allowed_modules = db.query(Institute.module_ids).filter(Institute.id == current_user.institute_id).first()
        allowed_modules = [int(mid) for mid in allowed_modules[0].split(",")] if allowed_modules and allowed_modules[0] else []
        for mid in all_module_ids:
            if mid not in allowed_modules:
                return JSONResponse(
                    status_code=400,
                    content={"message": "Invalid modules in permissions", "error": f"Module ID {mid} is not allowed for this institute"}
                )
        if role.id:
            existing_role = db.query(Role).filter(Role.id == role.id).first()
            if not existing_role:
                return JSONResponse(
                    status_code=404,
                    content={"message": "Role not found"}
                )
            existing_role.name = role.name
            existing_role.status = role.status
            existing_role.description = role.description
            if role.status == 0:
                add_role_permission = db.query(RolePermission).filter(
                    RolePermission.role_id == existing_role.id,
                    RolePermission.institute_id == current_user.institute_id,
                    RolePermission.status == 1
                ).first()
                if add_role_permission:
                    add_role_permission.status = 0
                    db.add(add_role_permission)
                res = {"message": "Role deleted successfully"}
            else:
                existing_role.add_permissions(db, role.permission, current_user)
                res = {"message": "Role updated successfully"}
            db.commit()
            db.refresh(existing_role)
            return JSONResponse(
                status_code=200,
                content=res
            )
        new_role = Role(**role.model_dump())
        new_role.institute_id = current_user.institute_id
        new_role.add_permissions(db, role.permission, current_user)
        db.add(new_role)
        db.commit()
        db.refresh(new_role)
        return JSONResponse(
            status_code=201,
            content={"message": "Role added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to add role", "error": str(e)}
        )

@institute_router.get("/get_roles")
@authenticate_request
def get_roles(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        # When institute_id == 0 (system user), fetch only system roles (institute_id == 0)
        # Otherwise fetch both system roles and roles belonging to the current user's institute.
        # Original code used incorrect AND conditions and misused except_() leading to a
        # "SELECT construct ... expected, got BinaryExpression" error. We simply exclude
        # Super Admin (id == 1) for non-system users via a normal filter condition.
        if current_user.institute_id == 0:
            roles_q = db.query(Role).filter(Role.status == 1, Role.institute_id == 0)
        else:
            roles_q = db.query(Role).filter(
                Role.status == 1,
                Role.institute_id.in_([0, current_user.institute_id])
            )
            # Exclude Super Admin role (id == 1) for non system users
            roles_q = roles_q.filter(Role.id != 1)

        roles = roles_q.order_by(Role.institute_id, Role.id).all()
        if not roles:
            return JSONResponse(
                status_code=404,
                content={"message": "No roles found"}
            )
        # Count users per role for current institute + system (0)
        all_role_count = {
            role: count for role, count in (
                db.query(Users.role, func.count(Users.id))
                .filter(
                    Users.institute_id.in_([current_user.institute_id, 0]),
                    Users.status == 1
                )
                .group_by(Users.role)
                .all()
            )
        }
        all_permissions = {role_perm.role_id: role_perm.module_ids for role_perm in db.query(RolePermission).filter(RolePermission.institute_id == current_user.institute_id, RolePermission.status == 1).all()}
        #serialize roles
        all_data = []
        for role in roles:
            user_count = all_role_count.get(role.id, 0)
            permission_count = len(all_permissions.get(role.id, "").split(",")) if all_permissions.get(role.id) else 0
            all_data.append({
                "id": role.id,
                "name": role.name,
                "description": role.description,
                "institute_id": role.institute_id,
                "system_role": True if role.institute_id == 0 else False,
                "permission_count": permission_count,
                "user_count": user_count,
                "status": role.status
            })
        return JSONResponse(
            status_code=200,
            content={"roles": all_data, "message": "Roles retrieved successfully"}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve roles", "error": str(e)}
        )
    
@institute_router.post("/get_role_permissions")
@authenticate_request
async def get_role_permissions(request: Request, role_permission: GetRolePermissionRequest, db: Session = Depends(get_db), current_user=None):
    try:
        role_id = role_permission.role_id

        institute_permission = db.query(Institute.module_ids).filter(Institute.id == current_user.institute_id).first()
        institute_permission = [int(mid) for mid in institute_permission[0].split(",")] if institute_permission and institute_permission[0] else []
        allowed_modules = db.query(Modules).filter(Modules.id.in_(institute_permission)).all()
        allowed_module_dict = {mod.id: mod.name for mod in allowed_modules}
        allowed_sub_modules = db.query(SubModules).filter(SubModules.module_id.in_(institute_permission)).all()
        allowed_sub_module_dict = {sub.id: sub.name for sub in allowed_sub_modules}
        module_sub_module_map = {}
        for sub in allowed_sub_modules:
            if sub.module_id not in module_sub_module_map:
                module_sub_module_map[sub.module_id] = []
            module_sub_module_map[sub.module_id].append({
                "id": sub.id,
                "name": sub.name
            })
        all_modules_data = []
        if role_id:
            role_permission_query = db.query(RolePermission).filter(RolePermission.role_id == role_id, RolePermission.institute_id == current_user.institute_id, RolePermission.status == 1).first()
            if role_permission_query:
                all_permission_modules = [int(mid) for mid in role_permission_query.module_ids.split(",")] if role_permission_query.module_ids else []
                all_permission_sub_modules = [int(smid) for smid in role_permission_query.sub_module_ids.split(",")] if role_permission_query.sub_module_ids else []
                for mod in allowed_modules:
                    if mod.id in all_permission_modules:
                        all_subs = module_sub_module_map.get(mod.id, [])
                        selected_subs = [sub for sub in all_subs if sub["id"] in all_permission_sub_modules]
                        all_modules_data.append({
                            "module_id": mod.id,
                            "module_name": mod.name,
                            "sub_modules": selected_subs,
                            "selected": True
                        })
            else:
                for mod in allowed_modules:
                    all_subs = module_sub_module_map.get(mod.id, [])
                    all_modules_data.append({
                        "module_id": mod.id,
                        "module_name": mod.name,
                        "sub_modules": all_subs,
                        "selected": False
                    })
        else:
            for mod in allowed_modules:
                all_subs = module_sub_module_map.get(mod.id, [])
                all_modules_data.append({
                    "module_id": mod.id,
                    "module_name": mod.name,
                    "sub_modules": all_subs,
                    "selected": False
                })
        return JSONResponse(
            status_code=200,
            content={
                "all_modules": all_modules_data,
                "message": "Role permissions retrieved successfully"
            }
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve role permissions", "error": str(e)}
        )
    
@institute_router.post("/add_role_permission")
@authenticate_request
def add_role_permission(request: Request, role_permission: AddRolePermissionSchema, db: Session = Depends(get_db), current_user=None):
    try:
        update_flag = True
        role = db.query(Role).filter(Role.id == role_permission.role_id).first()
        if not role:
            return JSONResponse(
                status_code=404,
                content={"message": "Role not found"}
            )
        
        add_role_permission = db.query(RolePermission).filter(
            RolePermission.role_id == role_permission.role_id,
            RolePermission.institute_id == current_user.institute_id
        ).first()

        if add_role_permission and role_permission.status == 0:
            add_role_permission.status = 0
            db.add(add_role_permission)
            db.commit()
            db.refresh(add_role_permission)
            return JSONResponse(
                status_code=200,
                content={"message": "Role permission deleted successfully"}
            )
        if not add_role_permission:
            update_flag = False
            add_role_permission = RolePermission()

        if module_ids:
            try:
                module_ids = [int(mid.strip()) for mid in module_ids.split(",")]
                add_role_permission.module_ids = ",".join(map(str, module_ids))
            except Exception as e:
                return JSONResponse(
                    status_code=400,
                    content={"message": "Invalid modules", "error": str(e)}
                )
        else:
            return JSONResponse(
                status_code=400,
                content={"message": "Modules are required"}
            )
        if sub_module_ids:
            try:
                sub_module_ids = [int(smid.strip()) for smid in sub_module_ids.split(",")]
                add_role_permission.sub_module_ids = ",".join(map(str, sub_module_ids))
            except Exception as e:
                return JSONResponse(
                    status_code=400,
                    content={"message": "Invalid sub-modules", "error": str(e)}
                )
        else:
            return JSONResponse(
                status_code=400,
                content={"message": "Sub-modules are required"}
            )
        if add_role_permission.created_by is None:
            add_role_permission.created_by = current_user.id
        add_role_permission.updated_by = current_user.id
        add_role_permission.status = 1

        db.add(add_role_permission)
        db.commit()
        if update_flag:
            return JSONResponse(
                status_code=200,
                content={"message": "Role permissions updated successfully"}
            )
        else:
            return JSONResponse(
                status_code=201,
                content={"message": "Role permissions created successfully"}
            )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to update role permissions", "error": str(e)}
        )

@institute_router.post("/add_institute")
@authenticate_request
def add_institute(request: Request, institute: AddInstituteSchema, db: Session = Depends(get_db), current_user=None):
    try:

        new_institute = Institute(**institute.model_dump())
        new_institute.created_at = datetime.datetime.now()
        new_institute.updated_at = datetime.datetime.now()

        try:
            module_ids = institute.module_ids.split(",")
            module_ids = [int(str(module_id.strip())) for module_id in module_ids]
        except Exception as e:
            return JSONResponse(
                status_code=400,
                content={"message": "Recived Invalid modules", "error": str(e)}
            )
        

        if institute.logo:
            try:
                logo_bytes = base64.b64decode(institute.logo)
                logo_name = f"{new_institute.name.replace(' ', '_').lower()}_logo.png"
                output_path = Path("institute_logos") / logo_name
                new_institute.logo = str(output_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with open(output_path, "wb") as f:
                    f.write(logo_bytes)
            except (base64.binascii.Error, ValueError) as e:
                print(f"Invalid base64 logo: {e}")

        db.add(new_institute)
        db.flush()  
        admin_user = new_institute.create_admin(db)
        role_permission = new_institute.setup_role_permission(db)
        if not role_permission:
            return JSONResponse(
                status_code=500,
                content={"message": "Failed to setup role permissions for the institute"}
            )
        role_permission.created_by = current_user.id
        role_permission.updated_by = current_user.id
        if not admin_user:
            return JSONResponse(
                status_code=500,
                content={"message": "Failed to create admin user for the institute"}
            )

        
        db.commit()
        db.refresh(new_institute)
        return JSONResponse(
            status_code=201,
            content={"message": "Institute added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@institute_router.get("/get_institutes")
@authenticate_request
async def get_institutes(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        institutes = db.query(Institute).all()
        all_data = []

        for institute in institutes:
            logo_path = institute.logo if institute.logo else None
            if logo_path and Path(logo_path).exists():
                with open(logo_path, "rb") as logo_file:
                    logo_base64 = base64.b64encode(logo_file.read()).decode('utf-8')
            else:
                logo_base64 = None

            if institute.created_by:
                created_by_user = db.query(Users).filter(Users.id == institute.created_by).first()
                created_by_name = f"{created_by_user.first_name} {created_by_user.last_name}" if created_by_user else "Unknown"
            else:
                created_by_name = "Unknown"

            if institute.updated_by:
                updated_by_user = db.query(Users).filter(Users.id == institute.updated_by).first()
                updated_by_name = f"{updated_by_user.first_name} {updated_by_user.last_name}" if updated_by_user else "Unknown"
            else:
                updated_by_name = "Unknown"

            all_data.append({
                "id": institute.id,
                "name": institute.name,
                "logo": logo_base64,
                "address": institute.address,
                "modules": institute.module_ids.split(",") if institute.module_ids else [],
                "phone_number": institute.phone_number,
                "email": institute.email,
                "type": institute.type,
                "created_at": str(institute.created_at),
                "updated_at": str(institute.updated_at),
                "prefix": institute.prefix,
                "website": institute.website,
                "established_year": institute.established_year,
                "status": institute.status,
                "created_by": institute.created_by,
                "updated_by": institute.updated_by,
                "created_by_name": created_by_name,
                "updated_by_name": updated_by_name

            })
        return JSONResponse(
            status_code=200,
            content={"message": "Institutes retrieved successfully", "data": all_data}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve institutes", "error": str(e)}
        )

@institute_router.get("/get_institute_modules")
@authenticate_request
async def get_institute_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    ins_modules = db.query(Institute.module_ids).filter(Institute.id == current_user.institute_id).first()
    if not ins_modules:
        return JSONResponse(
            status_code=404,
            content={"message": "No modules found for the institute"}
        )
    all_data = []
    ins_modules_list = ins_modules.module_ids.split(",") if ins_modules.module_ids else []
    all_modules = db.query(Modules).filter(Modules.id.in_(ins_modules_list)).all()
    all_sub_modules = db.query(SubModules).filter(SubModules.module_id.in_(ins_modules_list)).all()
    all_sub_modules_dict = {sub.module_id: [] for sub in all_sub_modules}
    for sub in all_sub_modules:
        all_sub_modules_dict[sub.module_id].append(sub)

    for module in all_modules:
        all_data.append({
            "id": module.id,
            "name": module.name,
            "sub_modules": [
                {
                    "id": sub.id,
                    "name": sub.name,
                }
                for sub in all_sub_modules_dict.get(module.id, [])
            ]
        })
    return JSONResponse(
        status_code=200,
        content={"message": "Modules retrieved successfully", "data": all_data}
    )