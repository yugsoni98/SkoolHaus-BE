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
    name: str

    model_config = {
        "from_attributes": True
    }

class AddSubModuleSchema(BaseModel):
    module_id: int
    name: str

    model_config = {
        "from_attributes": True
    }
class AddRoleSchema(BaseModel):
    name: str
    institute_id: int = 0
    module_ids: str | None = None
    sub_module_ids: str | None = None
    status: int = 1

    model_config = {
        "from_attributes": True
    }