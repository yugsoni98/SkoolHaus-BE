"""People, the accounts they sign in with, and how sign-in finds those accounts."""

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, TimestampMixin


class Person(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "person"

    first_name: Mapped[str] = mapped_column(String(100))
    middle_name: Mapped[str | None] = mapped_column(String(100), default=None)
    last_name: Mapped[str | None] = mapped_column(String(100), default=None)
    preferred_language: Mapped[str] = mapped_column(String(10), default="en")
    birth_date: Mapped[date | None] = mapped_column(default=None)
    gender: Mapped[str | None] = mapped_column(String(20), default=None)


class UserAccount(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "user_account"

    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), index=True)
    kind: Mapped[str] = mapped_column(String(12))  # staff, guardian, student
    status: Mapped[str] = mapped_column(String(12), default="invited")
    mfa_required: Mapped[bool] = mapped_column(Boolean, default=False)
    perm_version: Mapped[int] = mapped_column(Integer, default=1)
    last_sign_in_at: Mapped[datetime | None] = mapped_column(default=None)
    locked_until: Mapped[datetime | None] = mapped_column(default=None)
    invite_accepted_at: Mapped[datetime | None] = mapped_column(default=None)


class Credential(IdMixin, TimestampMixin, OrgScoped, Base):
    __tablename__ = "credential"
    __table_args__ = (UniqueConstraint("account_id", "type"),)

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    type: Mapped[str] = mapped_column(String(12))  # password, totp
    secret: Mapped[str] = mapped_column(Text)  # Argon2id hash or encrypted TOTP secret
    confirmed: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)
    last_totp_step: Mapped[int | None] = mapped_column(default=None)


class LoginIdentity(IdMixin, TimestampMixin, OrgScoped, Base):
    """A phone or email that opens an account. Readable across tenants only for the exact
    identifier being signed in with (see the row-level security policy)."""

    __tablename__ = "login_identity"
    __table_args__ = (UniqueConstraint("identifier", "account_id"),)

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # phone, email
    identifier: Mapped[str] = mapped_column(String(254), index=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)


class MfaRecoveryCode(IdMixin, TimestampMixin, OrgScoped, Base):
    __tablename__ = "mfa_recovery_code"

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(default=None)


class OtpChallenge(IdMixin, TimestampMixin, Base):
    """One-time code challenge. Not tenant data: keyed by an unguessable id."""

    __tablename__ = "otp_challenge"

    purpose: Mapped[str] = mapped_column(String(16))  # sign_in, reset, invite, mfa, select
    destination: Mapped[str] = mapped_column(String(254))
    code_hash: Mapped[str] = mapped_column(String(64))
    tries: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None] = mapped_column(default=None)
    payload: Mapped[dict[str, str]] = mapped_column(default=dict)


class AuthSession(IdMixin, TimestampMixin, OrgScoped, Base):
    __tablename__ = "session"

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    family_id: Mapped[uuid.UUID] = mapped_column(index=True)
    refresh_hash: Mapped[str | None] = mapped_column(String(64), unique=True, default=None)
    previous_refresh_hash: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    device_label: Mapped[str | None] = mapped_column(String(120), default=None)
    platform: Mapped[str | None] = mapped_column(String(20), default=None)
    first_ip: Mapped[str | None] = mapped_column(String(45), default=None)
    last_ip: Mapped[str | None] = mapped_column(String(45), default=None)
    signed_in_at: Mapped[datetime]
    last_used_at: Mapped[datetime]
    idle_expires_at: Mapped[datetime]
    absolute_expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None] = mapped_column(default=None)
    revoked_reason: Mapped[str | None] = mapped_column(String(40), default=None)
    impersonated_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    support_write: Mapped[bool] = mapped_column(Boolean, default=False)  # support sessions only
    note: Mapped[str | None] = mapped_column(Text, default=None)
