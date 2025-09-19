from datetime import datetime, date
from pydantic import BaseModel
from typing import List, Optional

class SubModuleSchema(BaseModel):
    id: int
    name: str

class ModuleSchema(BaseModel):
    module_id: str
    module_name: str
    sub_modules: List[SubModuleSchema]


class UserSchema(BaseModel):
    username: str
    email: str
    password: str
    first_name: str | None = None
    middle_name: str | None = None
    last_name: str | None = None
    status: int | None = None
    role: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_login: datetime | None = None
    address: str | None = None
    phone_number: str | None = None
    profile_picture: str | None = None
    city: int | None = None
    state: int | None = None
    country: int | None = None
    pincode: int | None = None
    created_by: int | None = None
    updated_by: int | None = None
    aadhaar_number: str | None = None
    pan_number: str | None = None
    institute_id: int | None = None
    rte: int | None = None
    dob: Optional[date]
    gender: str | None = None
    blood_group: str | None = None
    caste: str | None = None
    religion: str | None = None
    guardian_name: str | None = None
    guardian_phone_number: str | None = None
    guardian_email: str | None = None
    guardian_relation: str | None = None
    academic_year: int | None = None
    login_flag: int | None = None

    model_config = {
        "from_attributes": True
    }

class LoginRequest(BaseModel):
    username: str
    password: str

class LoginResponse(BaseModel):
    token: str
    message: str
    user : UserSchema
    permissions: list[ModuleSchema] = []
    acadmic_year_flag: int
    institute_name: str | None = None
    institute_logo: str | None = None

class LogoutRequest(BaseModel):
    token: str

class LogoutResponse(BaseModel):
    message: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

class ChangePasswordResponse(BaseModel):
    message: str