import traceback
from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from auth.models import LoginInfo
from users.models import Users
from auth.schemas import LoginRequest, LoginResponse, LogoutRequest, LogoutResponse, UserSchema
from core.utils import verify_password
from auth.db import get_db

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
        #permission and role check will be added here infuture
        return LoginResponse(token=login_info.token, message="Login successful", user=UserSchema.model_validate(user))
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
        