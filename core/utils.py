import datetime
from typing import Optional
from passlib.context import CryptContext
from jose import JWTError, jwt

from core.config import settings

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    print(f"[DEBUG] plain_password  = {plain_password!r}")
    print(f"[DEBUG] hashed_password = {hashed_password!r}")
    result = pwd_context.verify(plain_password, hashed_password)
    print(f"[DEBUG] verify result   = {result}")
    return result



# JWT helpers
def create_access_token(data: dict, expires_delta: Optional[datetime.timedelta] = None) -> str:
    """Create a signed JWT with expiry."""
    to_encode = data.copy()
    expire = datetime.datetime.utcnow() + (
        expires_delta or datetime.timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and verify a JWT. Returns the payload dict or None if invalid."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        return payload
    except JWTError:
        return None


# Misc helpers
def build_full_name(user: dict | None) -> str:
    if not user:
        return ""
    parts = [user.get("first_name"), user.get("middle_name"), user.get("last_name")]
    return " ".join([p for p in parts if p]).strip()


student_role_id = 3