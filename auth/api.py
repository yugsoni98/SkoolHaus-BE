"""
Auth API — Login, Logout, Change Password.

All endpoints are async. JWT is issued on login.
LoginInfo is written for audit and logout-tracking only.
"""

import traceback
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from auth.models import LoginInfo
from auth.schemas import (
    LoginRequest, LoginResponse, LogoutRequest, LogoutResponse,
    ChangePasswordRequest, ChangePasswordResponse,
)
from core.database import get_db
from core.decorators import authenticate_request
from core.exceptions import UnauthorizedException
from core.utils import verify_password, hash_password, create_access_token
from users.models import Users
from institute.models import Institute, RoleSubModulePermission, SubModules, Modules
from academic_year.models import AcademicYear
import base64

router = APIRouter()


@router.post("/login", response_model=LoginResponse)
async def login(request: LoginRequest, db: Session = Depends(get_db)):
    """
    Authenticate user and return a JWT access token along with
    role permissions, institute info, and academic year status.
    """
    try:
        user = db.query(Users).filter(Users.username == request.username).first()
        print(f"[DEBUG] login attempt: username={request.username!r}")
        print(f"[DEBUG] user found in DB: {user}")
        if user:
            print(f"[DEBUG] user.id={user.id}, user.institute_id={user.institute_id}, user.role={user.role}")
        if not user or not verify_password(request.password, user.password):
            return JSONResponse(status_code=401, content={"detail": "Invalid credentials"})


        # Deactivate previous sessions (for audit trail)
        db.query(LoginInfo).filter(
            LoginInfo.user_id == user.id,
            LoginInfo.is_active == 1,
        ).update({"is_active": 0})

        # Create session audit record
        login_info = LoginInfo(user_id=user.id)
        login_info.generate_token()
        user.last_login = login_info.created_at
        db.add(login_info)
        db.add(user)
        db.commit()

        # Issue JWT token — embeds user identity, avoids DB lookup on each request
        access_token = create_access_token(data={"sub": str(user.id)})

        ins_id = user.institute_id
        institute_name = ""
        institute_logo_b64 = ""

        if ins_id:
            institute_data = db.query(Institute.name, Institute.logo).filter(Institute.id == ins_id).first()
            if institute_data:
                institute_name = institute_data.name or ""
                if institute_data.logo:
                    try:
                        with open(institute_data.logo, "rb") as img:
                            institute_logo_b64 = base64.b64encode(img.read()).decode("utf-8")
                    except Exception:
                        institute_logo_b64 = ""

        academic_year_exists = db.query(AcademicYear.id).filter(
            AcademicYear.institute_id == ins_id,
            AcademicYear.status == 1,
        ).first()
        academic_year_flag = 1 if academic_year_exists else 0

        # Build permission tree from join table
        permission_list = []
        perm_rows = (
            db.query(RoleSubModulePermission)
            .filter(
                RoleSubModulePermission.role_id == user.role,
                RoleSubModulePermission.institute_id == ins_id,
            )
            .all()
        )

        if perm_rows:
            sub_module_ids = [r.sub_module_id for r in perm_rows]
            sub_modules = db.query(SubModules).filter(SubModules.id.in_(sub_module_ids)).all()
            sub_module_map = {s.id: s for s in sub_modules}
            module_ids = list({s.module_id for s in sub_modules})
            modules = db.query(Modules).filter(Modules.id.in_(module_ids)).all()
            module_map = {m.id: m for m in modules}

            # Group sub-modules under their parent module
            module_subs: dict = {}
            for sm in sub_modules:
                module_subs.setdefault(sm.module_id, []).append({"id": sm.id, "name": sm.name})

            for mod in modules:
                permission_list.append({
                    "module_id": str(mod.id),
                    "module_name": mod.name,
                    "sub_modules": module_subs.get(mod.id, []),
                })

        from auth.schemas import UserSchema
        print({
            "permissions": permission_list,
            "token": access_token,
            "user": UserSchema.model_validate(user),
            "message": "Login successful",
            "acadmic_year_flag": academic_year_flag,
            "institute_name": institute_name,
            "institute_logo": institute_logo_b64,
        })
        return {
            "permissions": permission_list,
            "token": access_token,
            "user": UserSchema.model_validate(user),
            "message": "Login successful",
            "acadmic_year_flag": academic_year_flag,
            "institute_name": institute_name,
            "institute_logo": institute_logo_b64,
        }

    except Exception as e:
        print(traceback.format_exc())
        db.rollback()
        return JSONResponse(status_code=500, content={"detail": str(e)})


@router.post("/logout", response_model=LogoutResponse)
async def logout(request: LogoutRequest, db: Session = Depends(get_db)):
    """Mark the login session as inactive (token revocation record)."""
    try:
        login_info = db.query(LoginInfo).filter(LoginInfo.token == request.token).first()
        if not login_info:
            return JSONResponse(status_code=401, content={"detail": "Invalid session token"})
        login_info.is_active = 0
        db.add(login_info)
        db.commit()
        return LogoutResponse(message="Logout successful")
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"detail": str(e)})


@router.post("/change_password", response_model=ChangePasswordResponse)
@authenticate_request
async def change_password(
    request: Request,
    change_password: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user=None,
):
    """Change the authenticated user's password."""
    try:
        user = db.query(Users).filter(Users.id == current_user.id).first()
        if not user:
            return JSONResponse(status_code=404, content={"detail": "User not found"})

        if not verify_password(change_password.old_password, user.password):
            return JSONResponse(status_code=401, content={"detail": "Invalid old password"})

        user.password = hash_password(change_password.new_password)
        user.login_flag = 1
        db.add(user)
        db.commit()
        return ChangePasswordResponse(message="Password changed successfully")
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"detail": str(e)})