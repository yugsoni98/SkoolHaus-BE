from functools import wraps
from fastapi import Request, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from auth.db import get_db
from auth.models import LoginInfo
from sqlalchemy.orm import Session
from users.models import Users
import inspect


# def authenticate_request(func):
#     @wraps(func)
#     async def wrapper(*args, **kwargs):
#         request: Request = kwargs.get("request") or next((a for a in args if isinstance(a, Request)), None)
#         if not request:
#             raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request object missing")

#         db: Session = next(get_db())  # Manually get DB session

#         auth_header = request.headers.get("Authorization")

#          # Check if the Authorization header is present and starts with "Bearer "
#         if not auth_header:
#             raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid Authorization header")

#         token = auth_header.replace("Bearer ", "").strip().strip('"')

#         login_info = db.query(LoginInfo).filter(LoginInfo.token == token, LoginInfo.is_active == 1).first()
#         if not login_info:
#             raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

#         current_user = db.query(Users).filter(Users.id == login_info.user_id).first()
#         kwargs["current_user"] = current_user
#         return await func(*args, **kwargs)

#     return wrapper

security = HTTPBearer()

def authenticate_request(func):
    @wraps(func)
    async def wrapper(*args, **kwargs):
        request: Request = kwargs.get("request") or next((a for a in args if isinstance(a, Request)), None)
        if not request:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request object missing")

        # Pull credentials from FastAPI's HTTPBearer
        credentials: HTTPAuthorizationCredentials = await security(request)
        if not credentials:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid Authorization header")

        token = credentials.credentials

        db: Session = next(get_db())  # manually get DB session

        login_info = db.query(LoginInfo).filter(
            LoginInfo.token == token,
            LoginInfo.is_active == 1
        ).first()

        if not login_info:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

        current_user = db.query(Users).filter(Users.id == login_info.user_id).first()
        kwargs["current_user"] = current_user
        if inspect.iscoroutinefunction(func):
            return await func(*args, **kwargs)
        else:
            return func(*args, **kwargs)

    return wrapper