import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.http.sensitive import Sensitive

Gender = Literal["male", "female", "transgender"]
Category = Literal["general", "sc", "st", "obc"]
Minority = Literal["muslim", "christian", "sikh", "buddhist", "parsi", "jain", "none"]
BloodGroup = Literal["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
PreviousStatus = Literal["same_school", "other_school", "anganwadi", "not_studying"]

HEALTH = Sensitive("health", "people.student.read_health")
SOCIAL = Sensitive("social", "people.student.read_social")
IDENTITY = Sensitive("identity", "people.student.read_identity")


class StudentProfile(BaseModel):
    """Fields that follow the UDISE+ student form. All optional so a school can fill them in
    over time."""

    mother_tongue: str | None = Field(default=None, max_length=10)
    social_category: Category | None = None
    minority: Minority | None = None
    bpl: bool | None = None
    aay: bool | None = None
    ews: bool | None = None
    cwsn: bool | None = None
    impairment_code: int | None = Field(default=None, ge=1, le=21)
    disability_percent: int | None = Field(default=None, ge=0, le=100)
    disability_certificate: bool | None = None
    blood_group: BloodGroup | None = None
    indian_national: bool | None = None
    out_of_school: bool | None = None
    custom: dict[str, Any] | None = None


class EnrolmentIn(BaseModel):
    section_id: uuid.UUID
    joined_on: date | None = None
    roll_number: int | None = Field(default=None, ge=1, le=999)
    house_id: uuid.UUID | None = None
    stream_id: uuid.UUID | None = None
    medium: str | None = Field(default=None, max_length=8)
    rte: bool = False
    previous_status: PreviousStatus | None = None
    board_reference: str | None = Field(default=None, max_length=100)
    exception_reason: str | None = Field(default=None, min_length=10, max_length=300)


class StudentIn(StudentProfile):
    school_id: uuid.UUID
    first_name: str = Field(min_length=1, max_length=100)
    middle_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    birth_date: date
    gender: Gender
    admission_date: date | None = None
    admission_number: str | None = Field(default=None, max_length=40)
    enrolment: EnrolmentIn | None = None


class StudentPatch(StudentProfile):
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    middle_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    birth_date: date | None = None
    gender: Gender | None = None
    reason: str | None = Field(default=None, min_length=10, max_length=300)


class IdentityIn(BaseModel):
    aadhaar: str | None = None
    name_as_aadhaar: str | None = Field(default=None, max_length=150)
    pen: str | None = None
    apaar_id: str | None = None
    clear_aadhaar: bool = False

    @field_validator("pen")
    @classmethod
    def _pen(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"\d{11,20}", v):
            raise ValueError("PEN is a number of 11 to 20 digits")
        return v

    @field_validator("apaar_id")
    @classmethod
    def _apaar(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"\d{12}", v):
            raise ValueError("an APAAR ID has 12 digits")
        return v


class StudentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    school_id: uuid.UUID
    person_id: uuid.UUID
    first_name: str
    middle_name: str | None
    last_name: str | None
    birth_date: date | None
    gender: str | None
    admission_number: str
    admission_date: date
    status: str
    pen: str | None
    apaar_id: str | None
    aadhaar: Annotated[str | None, IDENTITY] = None  # masked
    name_as_aadhaar: Annotated[str | None, IDENTITY] = None
    mother_tongue: str | None
    social_category: Annotated[str | None, SOCIAL] = None
    minority: Annotated[str | None, SOCIAL] = None
    bpl: Annotated[bool | None, SOCIAL] = None
    aay: Annotated[bool | None, SOCIAL] = None
    ews: Annotated[bool | None, SOCIAL] = None
    cwsn: Annotated[bool | None, HEALTH] = None
    impairment_code: Annotated[int | None, HEALTH] = None
    disability_percent: Annotated[int | None, HEALTH] = None
    disability_certificate: Annotated[bool | None, HEALTH] = None
    blood_group: Annotated[str | None, HEALTH] = None
    indian_national: bool
    out_of_school: bool
    custom: dict[str, Any]
    left_on: date | None
    leaving_reason: str | None
    enrolment: dict[str, Any] | None = None


class EnrolmentCreate(EnrolmentIn):
    student_id: uuid.UUID


class EnrolmentPatch(BaseModel):
    section_id: uuid.UUID | None = None
    roll_number: int | None = Field(default=None, ge=1, le=999)
    house_id: uuid.UUID | None = None
    stream_id: uuid.UUID | None = None
    medium: str | None = Field(default=None, max_length=8)
    rte: bool | None = None
    result: (
        Literal["promoted", "detained", "promoted_without_exam", "dropout", "repeater_by_choice"]
        | None
    ) = None
    marks_percent: Decimal | None = Field(default=None, ge=0, le=100)
    days_attended: int | None = Field(default=None, ge=0, le=366)
    move_on: date | None = None


class ElectivesIn(BaseModel):
    class_subject_ids: list[uuid.UUID] = Field(max_length=20)


class RollNumbersIn(BaseModel):
    order: Literal["first_name", "last_name", "admission_number", "gender_name"] | None = None
