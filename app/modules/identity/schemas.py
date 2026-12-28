import uuid
from typing import Literal

from pydantic import BaseModel, Field


class PasswordLoginIn(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class MfaLoginIn(BaseModel):
    ticket: str = Field(max_length=200)
    code: str = Field(min_length=6, max_length=12)


class OtpRequestIn(BaseModel):
    phone: str = Field(min_length=6, max_length=20)


class OtpVerifyIn(BaseModel):
    challenge_id: uuid.UUID
    code: str = Field(min_length=6, max_length=6)


class SelectOrgIn(BaseModel):
    ticket: str = Field(max_length=200)
    account_id: uuid.UUID


class InviteAcceptIn(BaseModel):
    challenge_id: uuid.UUID
    code: str = Field(min_length=6, max_length=6)
    password: str | None = Field(default=None, max_length=256)


class ResetRequestIn(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)


class ResetConfirmIn(BaseModel):
    challenge_id: uuid.UUID
    code: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=1, max_length=256)


class RefreshIn(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=200)


class OrgOptionOut(BaseModel):
    account_id: uuid.UUID
    org_id: uuid.UUID
    org_name: dict[str, str]
    kind: str


class SignInOut(BaseModel):
    status: Literal["signed_in", "mfa_required", "choose_organisation"]
    access_token: str | None = None
    token_type: str = "bearer"  # noqa: S105 - the token type name, not a secret
    expires_in: int | None = None
    refresh_token: str | None = None  # mobile clients only; web gets an HttpOnly cookie
    ticket: str | None = None
    options: list[OrgOptionOut] = []


class ChallengeOut(BaseModel):
    challenge_id: uuid.UUID
    message: str


class OkOut(BaseModel):
    ok: bool = True
