from datetime import datetime
from typing import List
from pydantic import BaseModel, field_validator


class AddInstituteSchema(BaseModel):
    name: str
    address: str | None = None
    phone_number: str
    email: str
    website: str | None = None
    established_year: int | None = None
    logo: str | None = None          # base64-encoded PNG
    type: int = 0                     # 0=school, 1=college
    prefix: str | None = None
    module_ids: List[int]             # list of module IDs to enable (replaces comma string)

    model_config = {"from_attributes": True}


class AddModuleSchema(BaseModel):
    id: int | None = None
    name: str

    model_config = {"from_attributes": True}


class AddSubModuleSchema(BaseModel):
    id: int | None = None
    module_id: int
    name: str

    model_config = {"from_attributes": True}


class GetRolePermissionRequest(BaseModel):
    role_id: int | None = None

    model_config = {"from_attributes": True}


class ModuleRoleSchema(BaseModel):
    module_id: int
    sub_module_ids: List[int]


class AddRoleSchema(BaseModel):
    id: int | None = None
    name: str
    description: str | None = None
    permission: List[ModuleRoleSchema] | None = []
    status: int = 1

    model_config = {"from_attributes": True}