from functools import wraps
from fastapi import Request, HTTPException, status, Depends
from sqlalchemy.orm import Session
from auth.db import get_db
from auth.models import LoginInfo

def authenticate_request(func):
    @wraps(func)
    async def wrapper(*args, request: Request, db: Session = Depends(get_db), **kwargs):
        auth_header = request.headers.get("Authorization")

        if not auth_header or not auth_header.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid Authorization header"
            )

        token = auth_header.replace("Bearer ", "").strip()

        try:
            login_info = db.query(LoginInfo).filter(LoginInfo.token == token, LoginInfo.is_active == 1).first()
            if not login_info:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
        except Exception:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Auth lookup failed")

        # Pass the login_info to route (can later fetch user from users table)
        return await func(*args, request=request, db=db, current_user=login_info, **kwargs)

    return wrapper
