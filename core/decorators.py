from functools import wraps
import inspect
from fastapi import Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from core.exceptions import UnauthorizedException
from core.database import get_db
from core.utils import decode_access_token

security = HTTPBearer()


def authenticate_request(func):
    """
    Decorator that validates a JWT Bearer token and injects `current_user`
    into the route handler's kwargs.

    Flow:
        1. Extract Bearer token from Authorization header.
        2. Decode & verify JWT (no DB hit).
        3. Query Users table once to get the full user object.
        4. Inject as `current_user=<Users instance>` kwarg.
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        request: Request = kwargs.get("request") or next(
            (a for a in args if isinstance(a, Request)), None
        )
        if not request:
            raise UnauthorizedException("Request object missing")

        # Extract token from Authorization header
        credentials: HTTPAuthorizationCredentials = await security(request)
        if not credentials:
            raise UnauthorizedException("Missing or invalid Authorization header")

        token = credentials.credentials

        # Verify JWT — no DB required
        payload = decode_access_token(token)
        if not payload:
            raise UnauthorizedException("Invalid or expired token")

        user_id: int = payload.get("sub")
        if not user_id:
            raise UnauthorizedException("Invalid token payload")

        # Single DB query per request to fetch the full user
        db = next(get_db())
        try:
            from users.models import Users  # local import to avoid circular deps
            current_user = db.query(Users).filter(Users.id == int(user_id), Users.status == 1).first()
            if not current_user:
                raise UnauthorizedException("User not found or inactive")
        finally:
            db.close()

        kwargs["current_user"] = current_user

        if inspect.iscoroutinefunction(func):
            return await func(*args, **kwargs)
        else:
            return func(*args, **kwargs)

    return wrapper