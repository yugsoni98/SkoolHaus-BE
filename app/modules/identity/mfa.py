"""Setting up and removing the authenticator app, and one-use recovery codes."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import ValidationFailed
from app.modules.identity import totp
from app.modules.identity.models import Credential, MfaRecoveryCode, UserAccount

RECOVERY_CODES = 10


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.replace("-", "").lower().encode()).hexdigest()


async def begin_setup(session: AsyncSession, account: UserAccount, label: str) -> tuple[str, str]:
    """Create (or replace) an unconfirmed secret. Returns (secret, otpauth URI)."""
    secret = totp.new_secret()
    existing = await totp.totp_credential(session, account.id)
    if existing is not None and existing.confirmed:
        raise ValidationFailed("Remove the current authenticator first", code="mfa.already_set_up")
    if existing is not None:
        existing.secret = totp.encrypt_secret(secret)
        existing.last_totp_step = None
    else:
        session.add(
            Credential(
                id=uuid7(),
                org_id=account.org_id,
                account_id=account.id,
                type="totp",
                secret=totp.encrypt_secret(secret),
                confirmed=False,
            )
        )
    await session.flush()
    return secret, totp.provisioning_uri(secret, label)


async def _audit(
    session: AsyncSession, org_id: uuid.UUID, account_id: uuid.UUID, action: str
) -> None:
    from app.modules.audit.writer import audit

    await audit(session, action, org_id=org_id, target_type="account", target_id=account_id)


async def confirm_setup(session: AsyncSession, account: UserAccount, code: str) -> list[str]:
    cred = await totp.totp_credential(session, account.id)
    if cred is None or cred.confirmed:
        raise ValidationFailed("Start the authenticator setup first", code="mfa.not_started")
    if not await totp.verify_totp(session, cred, code):
        raise ValidationFailed("The code is wrong", code="mfa.code_invalid")
    cred.confirmed = True
    await session.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.account_id == account.id))
    codes = []
    for _ in range(RECOVERY_CODES):
        raw = secrets.token_hex(4)
        code_text = f"{raw[:4]}-{raw[4:]}"
        codes.append(code_text)
        session.add(
            MfaRecoveryCode(
                id=uuid7(),
                org_id=account.org_id,
                account_id=account.id,
                code_hash=_hash_code(code_text),
            )
        )
    await session.flush()
    await emit(session, "identity.mfa.enabled", {"account_id": str(account.id)})
    await _audit(session, account.org_id, account.id, "auth.mfa.enabled")
    return codes


async def remove(session: AsyncSession, account: UserAccount) -> None:
    if account.mfa_required:
        raise ValidationFailed(
            "Your role requires an authenticator app", code="mfa.required_by_role"
        )
    await session.execute(
        delete(Credential).where(Credential.account_id == account.id, Credential.type == "totp")
    )
    await session.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.account_id == account.id))
    await emit(session, "identity.mfa.removed", {"account_id": str(account.id)})
    await _audit(session, account.org_id, account.id, "auth.mfa.removed")


async def use_recovery_code(session: AsyncSession, account_id: uuid.UUID, code: str) -> bool:
    if len(code.replace("-", "")) != 8:
        return False
    used = (
        await session.execute(
            update(MfaRecoveryCode)
            .where(
                MfaRecoveryCode.account_id == account_id,
                MfaRecoveryCode.code_hash == _hash_code(code),
                MfaRecoveryCode.used_at.is_(None),
            )
            .values(used_at=datetime.now(UTC))
            .returning(MfaRecoveryCode.id, MfaRecoveryCode.org_id)
        )
    ).first()
    if used is not None:
        await _audit(session, used[1], account_id, "auth.mfa.recovery_code_used")
    return used is not None


async def remaining_recovery_codes(session: AsyncSession, account_id: uuid.UUID) -> int:
    rows = await session.execute(
        select(MfaRecoveryCode.id).where(
            MfaRecoveryCode.account_id == account_id, MfaRecoveryCode.used_at.is_(None)
        )
    )
    return len(rows.all())
