from datetime import datetime, timedelta
from typing import Optional
from passlib.context import CryptContext

# SECRET KEY for JWT
SECRET_KEY = "your_super_secret_key"  # store in env in production
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def build_full_name(user: dict | None) -> str:
    if not user:
        return ""
    parts = [user.get("first_name"), user.get("middle_name"), user.get("last_name")]
    return " ".join([p for p in parts if p]).strip()

student_role_id = 3