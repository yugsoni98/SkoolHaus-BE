import uuid
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from app.core.text import Clean, CleanOrNone
from app.modules.people.schemas import Gender, PreviousStatus, Relation


class CycleIn(BaseModel):
    year_id: uuid.UUID
    name: Annotated[str, Clean, Field(min_length=3, max_length=80)]
    opens_on: date
    closes_on: date
    required_documents: list[str] = Field(default=["birth_certificate", "photo"], max_length=12)


class CyclePatch(BaseModel):
    name: Annotated[str | None, Clean] = Field(default=None, min_length=3, max_length=80)
    opens_on: date | None = None
    closes_on: date | None = None
    status: Literal["draft", "open", "closed"] | None = None
    required_documents: list[str] | None = Field(default=None, max_length=12)


class SeatIn(BaseModel):
    grade_level: str = Field(max_length=8)
    total_seats: int = Field(ge=0, le=2000)
    rte_seats: int | None = Field(default=None, ge=0, le=2000)
    rte_reason: str | None = Field(default=None, min_length=10, max_length=300)
    quotas: dict[str, int] = {}


class SeatsIn(BaseModel):
    seats: list[SeatIn] = Field(max_length=20)


class EnquiryIn(BaseModel):
    cycle_id: uuid.UUID
    child_name: Annotated[str, Clean, Field(min_length=1, max_length=150)]
    birth_date: date | None = None
    grade_level: str = Field(max_length=8)
    guardian_name: Annotated[str, Clean, Field(min_length=1, max_length=150)]
    phone: str = Field(max_length=20)
    email: str | None = Field(default=None, max_length=254)
    source: Literal["walk_in", "phone", "website", "referral", "social", "other"] = "walk_in"
    follow_up_on: date | None = None
    note: str | None = Field(default=None, max_length=500)


class EnquiryPatch(BaseModel):
    status: Literal["new", "contacted", "visit", "dropped"] | None = None
    follow_up_on: date | None = None
    assigned_to: uuid.UUID | None = None
    note: str | None = Field(default=None, max_length=500)


class ChildIn(BaseModel):
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    middle_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    birth_date: date
    gender: Gender
    previous_school: str | None = Field(default=None, max_length=150)
    previous_status: PreviousStatus | None = None
    social_category: Literal["general", "sc", "st", "obc"] | None = None
    ews: bool | None = None
    cwsn: bool | None = None
    # From the child's last school; they also find a pupil the school already has.
    pen: str | None = Field(default=None, pattern=r"^\d{11,20}$")
    apaar_id: str | None = Field(default=None, pattern=r"^\d{12}$")


class ApplicantGuardian(BaseModel):
    relation: Relation
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=254)
    occupation: str | None = Field(default=None, max_length=100)


class ApplicationIn(BaseModel):
    cycle_id: uuid.UUID
    grade_level: str = Field(max_length=8)
    pool: Literal["general", "rte"] = "general"
    child: ChildIn
    guardians: list[ApplicantGuardian] = Field(min_length=1, max_length=4)
    priority: dict[str, Any] = {}
    age_override_reason: str | None = Field(default=None, min_length=10, max_length=300)
    enquiry_id: uuid.UUID | None = None


class StatusIn(BaseModel):
    to: Literal[
        "submitted",
        "needs_fixing",
        "verified",
        "offered",
        "accepted",
        "waitlisted",
        "rejected",
        "withdrawn",
    ]
    note: str | None = Field(default=None, max_length=500)


class AssessmentIn(BaseModel):
    note: str = Field(min_length=3, max_length=500)
    score: int | None = Field(default=None, ge=0, le=100)


class DrawIn(BaseModel):
    grade_level: str = Field(max_length=8)
    pool: Literal["general", "rte"]
    seed: str | None = Field(default=None, min_length=8, max_length=64)


class EnrolIn(BaseModel):
    section_id: uuid.UUID
    admission_date: date | None = None
    exception_reason: str | None = Field(default=None, min_length=10, max_length=300)
    board_reference: str | None = Field(default=None, max_length=100)
    # The child is already on record (see the possible_duplicate answer): admit that pupil
    # again instead of making a new record, or give a reason to make one anyway.
    link_student_id: uuid.UUID | None = None
    create_anyway_reason: str | None = Field(default=None, min_length=10, max_length=300)


class OtpIn(BaseModel):
    phone: str = Field(max_length=20)


class PublicApplicationIn(ApplicationIn):
    challenge_id: uuid.UUID
    code: str = Field(min_length=6, max_length=6)
