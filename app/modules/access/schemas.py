import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ScopeType = Literal["organisation", "schools", "sections", "children", "self"]


class PermissionOut(BaseModel):
    code: str
    module_key: str
    description: str
    sensitive: bool


class RoleIn(BaseModel):
    name: dict[str, str] = Field(min_length=1)
    codes: list[str] = []
    mfa_required: bool = False


class RolePatch(BaseModel):
    name: dict[str, str] | None = None
    codes: list[str] | None = None


class RoleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: dict[str, str]
    template_key: str | None
    system: bool
    mfa_required: bool
    codes: list[str] = []


class AssignmentIn(BaseModel):
    account_id: uuid.UUID
    role_id: uuid.UUID
    scope_type: ScopeType
    school_ids: list[uuid.UUID] = []


class AssignmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    role_id: uuid.UUID
    scope_type: str
    school_ids: list[uuid.UUID]
    valid_from: datetime
    valid_until: datetime | None
    granted_by: uuid.UUID | None


class MeOut(BaseModel):
    account_id: uuid.UUID
    org_id: uuid.UUID
    kind: str
    first_name: str
    last_name: str | None
    preferred_language: str
    mfa_enabled: bool
    supported_by: uuid.UUID | None


class MyPermissionsOut(BaseModel):
    codes: dict[str, dict[str, object]]
    roles: list[str]
