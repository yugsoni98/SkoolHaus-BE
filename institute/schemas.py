from datetime import datetime
from pydantic import BaseModel

class AddInstituteSchema(BaseModel):
    name: str
    address: str | None = None
    phone_number: str
    email: str
    website: str | None = None
    established_year: int | None = None
    logo: str | None = None
    type: int = 0  # 0 for school, 1 for college
    module_ids: str


    model_config = {
        "from_attributes": True
    }
class AddModuleSchema(BaseModel):
    id: int | None = None
    name: str

    model_config = {
        "from_attributes": True
    }

class AddSubModuleSchema(BaseModel):
    id: int | None = None
    module_id: int
    name: str

    model_config = {
        "from_attributes": True
    }

class GetRolePermissionRequest(BaseModel):
    role_id: int | None = None

    model_config = {
        "from_attributes": True
    }

class ModuleRoleSchema(BaseModel):
    module_id: int
    sub_module_ids: list[int]
class AddRoleSchema(BaseModel):
    id: int | None = None
    name: str
    description: str | None = None
    permission: list[ModuleRoleSchema] | None = []
    status: int = 1

    model_config = {
        "from_attributes": True
    }

class AddRolePermissionSchema(BaseModel):
    id: int | None = None
    role_id: int
    module_ids: str
    sub_module_ids: str
    status: int = 1

    model_config = {
        "from_attributes": True
    }