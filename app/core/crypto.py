"""Field encryption for government numbers, and Aadhaar checks.

Aadhaar is never required. When a school stores one, it is encrypted with its own key and only
the last four digits are kept in the clear for display.
"""

import base64
import hashlib
import hmac
import re

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings


def key_list(setting: str) -> list[str]:
    """A key setting: one key, or several separated by commas, newest first."""
    return [k.strip() for k in setting.split(",") if k.strip()]


def multi_fernet(purpose: str, setting: str) -> MultiFernet:
    """Writes with the newest key and reads with any of them. Only local and test may fall
    back to SECRET_KEY; settings refuse to start anywhere else without real keys."""
    s = get_settings()
    materials = key_list(setting)
    if not materials:
        if s.is_deployed:
            raise RuntimeError("encryption keys are missing")
        materials = [s.secret_key]
    return MultiFernet(
        [
            Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"{purpose}:{m}".encode()).digest()))
            for m in materials
        ]
    )


def _fernet(purpose: str) -> MultiFernet:
    return multi_fernet(purpose, get_settings().identity_encryption_key)


def encrypt_field(value: str, purpose: str = "identity") -> str:
    return _fernet(purpose).encrypt(value.encode()).decode()


def decrypt_field(token: str, purpose: str = "identity") -> str:
    try:
        return _fernet(purpose).decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("cannot decrypt field") from exc


def reencrypt_field(token: str, purpose: str = "identity") -> str:
    """The same value under the newest key, for moving stored data off an old key."""
    try:
        return _fernet(purpose).rotate(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("cannot decrypt field") from exc


def _index_keys(purpose: str) -> list[bytes]:
    """Keys for a blind index, one per identity encryption key, newest first. Kept apart from
    the encryption keys themselves by the prefix, so neither can stand in for the other."""
    s = get_settings()
    materials = key_list(s.identity_encryption_key)
    if not materials:
        if s.is_deployed:
            raise RuntimeError("encryption keys are missing")
        materials = [s.secret_key]
    return [hashlib.sha256(f"blind-index:{purpose}:{m}".encode()).digest() for m in materials]


def blind_index(value: str, purpose: str) -> str:
    """A keyed fingerprint (HMAC-SHA256) of a government number, to find a record by the
    number without storing it. Written with the newest key."""
    return hmac.new(_index_keys(purpose)[0], value.encode(), hashlib.sha256).hexdigest()


def blind_indexes(value: str, purpose: str) -> list[str]:
    """The number's fingerprint under every key, for lookups: a record written before a key
    rotation still carries the old key's fingerprint until it is saved again."""
    return [hmac.new(k, value.encode(), hashlib.sha256).hexdigest() for k in _index_keys(purpose)]


# Verhoeff tables, as UIDAI uses for the last digit of an Aadhaar number.
_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def verhoeff_ok(number: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def clean_aadhaar(value: str) -> str:
    """12 digits, not starting with 0 or 1, with a valid check digit. Spaces are allowed."""
    digits = re.sub(r"[\s-]", "", value)
    if not re.fullmatch(r"[2-9]\d{11}", digits) or not verhoeff_ok(digits):
        raise ValueError("That isn't a valid Aadhaar number")
    return digits


def mask_aadhaar(last4: str | None) -> str | None:
    return f"XXXX XXXX {last4}" if last4 else None
