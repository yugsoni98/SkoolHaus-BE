"""Argon2id hashing and the password rules: 10+ characters and not a common password."""

from functools import lru_cache
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import get_settings
from app.core.http.errors import ValidationFailed

MIN_LENGTH = 10
MAX_LENGTH = 128
_COMMON = Path(__file__).parent / "data" / "common_passwords.txt"


@lru_cache
def _hasher() -> PasswordHasher:
    s = get_settings()
    return PasswordHasher(
        time_cost=s.argon2_time_cost,
        memory_cost=s.argon2_memory_kib,
        parallelism=s.argon2_parallelism,
    )


@lru_cache
def _common() -> frozenset[str]:
    return frozenset(_COMMON.read_text(encoding="utf-8").split())


# A real hash of a random value, so checks for unknown users take the same time.
_DUMMY_HASH: str | None = None


def hash_password(password: str) -> str:
    return _hasher().hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher().verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def burn_time() -> None:
    """Spend one verification's worth of time when no account matched."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _hasher().hash("dummy-password-for-timing")
    verify_password(_DUMMY_HASH, "not-the-password")


def needs_rehash(stored_hash: str) -> bool:
    return _hasher().check_needs_rehash(stored_hash)


def check_password_rules(password: str, *, identifiers: tuple[str, ...] = ()) -> None:
    if len(password) < MIN_LENGTH:
        raise ValidationFailed(f"Use at least {MIN_LENGTH} characters", code="password.too_short")
    if len(password) > MAX_LENGTH:
        raise ValidationFailed("Password is too long", code="password.too_long")
    lowered = password.lower()
    if lowered in _common():
        raise ValidationFailed("This password is too common", code="password.too_common")
    for ident in identifiers:
        if ident and ident.lower().lstrip("+") in lowered:
            raise ValidationFailed(
                "Don't use your phone or email in the password", code="password.has_identifier"
            )
