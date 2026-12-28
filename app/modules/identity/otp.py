"""One-time codes: 6 digits, stored only as a keyed hash, 5 tries, short life."""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db.ids import uuid7
from app.core.http.errors import ValidationFailed
from app.core.logging import get_logger
from app.modules.identity.models import OtpChallenge

MAX_TRIES = 5
log = get_logger(__name__)


class OtpSender(Protocol):
    async def send(self, destination: str, code: str, purpose: str, language: str) -> None: ...


@dataclass
class FakeOtpSender:
    """Test inbox; in local development it also prints the code to the console."""

    inbox: dict[str, list[str]]

    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        self.inbox.setdefault(destination, []).append(code)
        if get_settings().app_env == "local":
            print(f"[dev OTP] {purpose} code for {destination}: {code}")


_fake = FakeOtpSender(inbox={})


def get_sender() -> OtpSender:
    return _fake


def fake_inbox() -> dict[str, list[str]]:
    return _fake.inbox


def _hash(challenge_id: uuid.UUID, code: str) -> str:
    key = get_settings().secret_key.encode()
    return hmac.new(key, f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


async def create_challenge(
    session: AsyncSession,
    purpose: str,
    destination: str,
    payload: dict[str, str] | None = None,
    *,
    send: bool = True,
    language: str = "en",
) -> uuid.UUID:
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = OtpChallenge(
        id=uuid7(),
        purpose=purpose,
        destination=destination,
        tries=0,
        expires_at=datetime.now(UTC) + timedelta(seconds=get_settings().otp_ttl_seconds),
        payload=payload or {},
        code_hash="",
    )
    challenge.code_hash = _hash(challenge.id, code)
    session.add(challenge)
    await session.flush()
    if send:
        await get_sender().send(destination, code, purpose, language)
    return challenge.id


async def create_ticket(
    session: AsyncSession, purpose: str, payload: dict[str, str], ttl_seconds: int = 300
) -> str:
    """A one-use opaque ticket (MFA step, organisation choice) returned to the client."""
    secret = secrets.token_urlsafe(24)
    challenge = OtpChallenge(
        id=uuid7(),
        purpose=purpose,
        destination="",
        tries=0,
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        payload=payload,
        code_hash="",
    )
    challenge.code_hash = _hash(challenge.id, secret)
    session.add(challenge)
    await session.flush()
    return f"{challenge.id}.{secret}"


async def use_ticket(session: AsyncSession, ticket: str, purpose: str) -> dict[str, str]:
    try:
        raw_id, secret = ticket.split(".", 1)
        challenge_id = uuid.UUID(raw_id)
    except ValueError as exc:
        raise ValidationFailed("ticket is not valid", code="auth.ticket_invalid") from exc
    return await verify_challenge(session, challenge_id, secret, purpose)


async def _spend_try(challenge_id: uuid.UUID, purpose: str) -> tuple[str, dict[str, str]] | None:
    """Count the try in its own committed transaction, so a failed request can't undo it."""
    from app.core.db.engine import get_sessionmaker

    async with get_sessionmaker()() as s, s.begin():
        row = (
            await s.execute(
                update(OtpChallenge)
                .where(
                    OtpChallenge.id == challenge_id,
                    OtpChallenge.purpose == purpose,
                    OtpChallenge.used_at.is_(None),
                    OtpChallenge.expires_at > func.now(),
                    OtpChallenge.tries < MAX_TRIES,
                )
                .values(tries=OtpChallenge.tries + 1)
                .returning(OtpChallenge.code_hash, OtpChallenge.payload)
            )
        ).one_or_none()
    return (row[0], dict(row[1])) if row else None


async def verify_challenge(
    session: AsyncSession, challenge_id: uuid.UUID, code: str, purpose: str
) -> dict[str, str]:
    """Return the challenge payload if the code is right. Every try counts, right or wrong."""
    invalid = ValidationFailed("The code is wrong or has expired", code="auth.code_invalid")
    spent = await _spend_try(challenge_id, purpose)
    if spent is None:
        raise invalid
    code_hash, payload = spent
    if not hmac.compare_digest(code_hash, _hash(challenge_id, code)):
        raise invalid
    used = (
        await session.execute(
            update(OtpChallenge)
            .where(OtpChallenge.id == challenge_id, OtpChallenge.used_at.is_(None))
            .values(used_at=datetime.now(UTC))
            .returning(OtpChallenge.id)
        )
    ).scalar_one_or_none()
    if used is None:
        raise invalid
    return payload
