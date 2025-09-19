import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from auth.models import LoginInfo
from institute.models import Modules, RolePermission, SubModules, Institute
from users.models import Users
from auth.schemas import *
from core.utils import verify_password, hash_password
from core.decorators import authenticate_request
from auth.db import get_db
from academic_year.models import AcademicYear

router = APIRouter()

@router.post("/login", response_model=LoginResponse)
def login(request: LoginRequest, db: Session = Depends(get_db)):
    try:
        user = db.query(Users).filter(Users.username == request.username).first()
        if not user or not verify_password(request.password, user.password):
            return JSONResponse(status_code=401, content={"detail": "Invalid credentials"})
        already_logged_in = db.query(LoginInfo).filter(LoginInfo.user_id == user.id, LoginInfo.is_active == 1)
        if already_logged_in:
            for session in already_logged_in.all():
                # Deactivate previous login session
                session.is_active = 0
                db.add(session)
            # db.commit()

        login_info = LoginInfo(
            user_id=user.id,
            # ipaddress=request.client.host,
            # browser=request.headers.get("User-Agent"),
            # device=request.headers.get("Device"),
        )
        login_info.generate_token()
        user.last_login = login_info.created_at
        db.add(user)
        db.add(login_info)
        db.commit()
        ins_id = user.institute_id
        institute_data = db.query(Institute.name, Institute.logo).filter(Institute.id == ins_id).first()
        # Compute name and logo (base64) without mutating the Row object
        institute_name = ""
        institute_logo_b64 = ""
        if institute_data:
            institute_name = institute_data.name
            logo_path = institute_data.logo
            if logo_path:
                try:
                    # open image and convert to base64
                    with open(logo_path, "rb") as image_file:
                        import base64
                        institute_logo_b64 = base64.b64encode(image_file.read()).decode('utf-8')
                except Exception:
                    # If the logo path is invalid/unreadable, leave as empty string
                    institute_logo_b64 = ""
                
        acadmic_year = db.query(AcademicYear).filter(AcademicYear.institute_id == ins_id, AcademicYear.status == 1).first()
        acadmic_year_flag = 0
        if acadmic_year:
            acadmic_year_flag = 1
        #permission and role check will be added here infuture
        permission_list = []
        all_role_permission = db.query(RolePermission).filter(RolePermission.role_id == user.role, RolePermission.institute_id == ins_id).first()
        if all_role_permission:
            all_module_list = all_role_permission.module_ids.split(",") if all_role_permission.module_ids else []
            all_module_dict = {mod.id: mod.name for mod in db.query(Modules).filter(Modules.id.in_(all_module_list)).all()}
            all_sub_module_list = all_role_permission.sub_module_ids.split(",") if all_role_permission.sub_module_ids else []
            all_sub_module = db.query(SubModules).filter(SubModules.id.in_(all_sub_module_list)).all()
            all_sub_module_dict = {sub.module_id: [] for sub in all_sub_module}
            for sub in all_sub_module:
                all_sub_module_dict[sub.module_id].append(sub)
            for i in all_module_list:
                module_name = all_module_dict.get(int(i))
                permission_list.append({
                    "module_id": i,
                    "module_name": module_name,
                    "sub_modules": [{
                        "id": sub.id,
                        "name": sub.name
                    } for sub in all_sub_module_dict.get(int(i), [])]
                })

        # return JSONResponse(status_code=200, content={"permissions": permission_list,
        #                                               "token": login_info.token,
        #                                               "user": UserSchema.model_validate(user).dict(),
        #                                               "message": "Login successful"
        #                                           })
        return {
            "permissions": permission_list,
            "token": login_info.token,
            "user": UserSchema.model_validate(user),
            "message": "Login successful",
            "acadmic_year_flag": acadmic_year_flag,
            "institute_name": institute_name,
            "institute_logo": institute_logo_b64
        }
        # return LoginResponse(token=login_info.token, message="Login successful", user=UserSchema.model_validate(user))
    except Exception as e:
        print(traceback.format_exc())
        db.rollback()
        return JSONResponse(status_code=500, content={"detail": str(e)})

@router.post("/logout", response_model=LogoutResponse)
def logout(request: LogoutRequest, db: Session = Depends(get_db)):
    try:
        login_info = db.query(LoginInfo).filter(LoginInfo.token == request.token).first()
        if not login_info:
            return JSONResponse(status_code=401, content={"detail": "Invalid token"})
        login_info.is_active = 0
        db.add(login_info)


        db.commit()
        return LogoutResponse(message="Logout successful")
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"detail": str(e)})
        

@router.post('/change_password')
@authenticate_request
def change_password(request:Request,change_password: ChangePasswordRequest, db: Session = Depends(get_db), current_user=None):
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