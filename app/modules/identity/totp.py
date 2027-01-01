"""Authenticator-app codes (TOTP, RFC 6238): 30-second steps, one step of drift, each code once."""

import time
from datetime import UTC, datetime

import pyotp
from cryptography.fernet import InvalidToken, MultiFernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import multi_fernet
from app.modules.identity.models import Credential

ISSUER = "SkoolHaus"


def _fernet() -> MultiFernet:
    return multi_fernet("totp", get_settings().totp_encryption_key)


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def reencrypt_secret(token: str) -> str:
    """The same secret under the newest key."""
    return _fernet().rotate(token.encode()).decode()


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("TOTP secret could not be decrypted") from exc


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, label: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=label, issuer_name=ISSUER)


def matching_step(secret: str, code: str, at: float | None = None) -> int | None:
    """Return the time step the code belongs to (now, or one step either side), else None."""
    if not (len(code) == 6 and code.isdigit()):
        return None
    totp = pyotp.TOTP(secret)
    now = at if at is not None else time.time()
    step = int(now // totp.interval)
    for candidate in (step, step - 1, step + 1):
        if pyotp.utils.strings_equal(totp.at(candidate * totp.interval), code):
            return candidate
    return None


async def totp_credential(session: AsyncSession, account_id: object) -> Credential | None:
    return (
        await session.execute(
            select(Credential).where(Credential.account_id == account_id, Credential.type == "totp")
        )
    ).scalar_one_or_none()


async def verify_totp(session: AsyncSession, cred: Credential, code: str) -> bool:
    step = matching_step(decrypt_secret(cred.secret), code)
    if step is None or (cred.last_totp_step is not None and step <= cred.last_totp_step):
        return False
    cred.last_totp_step = step
    cred.last_used_at = datetime.now(UTC)
    await session.flush()
    return True
