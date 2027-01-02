import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.http.sensitive import Sensitive
from app.core.text import Clean, CleanOrNone

Gender = Literal["male", "female", "transgender"]
Category = Literal["general", "sc", "st", "obc"]
Minority = Literal["muslim", "christian", "sikh", "buddhist", "parsi", "jain", "none"]
BloodGroup = Literal["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
PreviousStatus = Literal["same_school", "other_school", "anganwadi", "not_studying"]

HEALTH = Sensitive("health", "people.student.read_health")
SOCIAL = Sensitive("social", "people.student.read_social")
IDENTITY = Sensitive("identity", "people.student.read_identity")
# PEN and APAAR ID: government numbers that follow the child for life. The office, the
# principal, the class teacher and the family see them; subject teachers and the accounts
# office don't.
GOV_ID = Sensitive("gov_id", "people.student.read_ids")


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


class ExistingCheck(BaseModel):
    """What the admission knows that can find the same child on record: guardian phones
    and the child's Aadhaar, PEN or APAAR ID. Used only for the check, never stored."""

    phones: list[str] = Field(default=[], max_length=6)
    aadhaar: str | None = Field(default=None, max_length=20)
    pen: str | None = Field(default=None, max_length=20)
    apaar_id: str | None = Field(default=None, max_length=12)


class StudentIn(StudentProfile):
    school_id: uuid.UUID
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    middle_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    birth_date: date
    gender: Gender
    admission_date: date | None = None
    admission_number: str | None = Field(default=None, max_length=40)
    enrolment: EnrolmentIn | None = None
    existing_check: ExistingCheck | None = None
    # A new record although it looks like a pupil on record; kept in the audit log.
    create_anyway_reason: str | None = Field(default=None, min_length=10, max_length=300)


class MatchIn(ExistingCheck):
    school_id: uuid.UUID
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    birth_date: date | None = None


class ReadmitIn(BaseModel):
    enrolment: EnrolmentIn
    reason: str | None = Field(default=None, max_length=300)


class StudentPatch(StudentProfile):
    first_name: Annotated[str | None, Clean] = Field(default=None, min_length=1, max_length=100)
    middle_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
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
    pen: Annotated[str | None, GOV_ID] = None
    apaar_id: Annotated[str | None, GOV_ID] = None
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


Relation = Literal["mother", "father", "guardian", "grandparent", "sibling", "other"]
Education = Literal[
    "primary", "upper_primary", "secondary", "higher_secondary", "above_higher_secondary", "none"
]
Income = Literal["below_1l", "1l_3l", "3l_5l", "5l_10l", "above_10l"]


class GuardianIn(BaseModel):
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    phones: list[str] = Field(default=[], max_length=3)
    email: str | None = Field(default=None, max_length=254)
    occupation: str | None = Field(default=None, max_length=100)
    education_level: Education | None = None
    income_band: Income | None = None
    address: dict[str, Any] | None = None
    preferred_language: str = Field(default="en", max_length=10)


class GuardianPatch(BaseModel):
    first_name: Annotated[str | None, Clean] = Field(default=None, min_length=1, max_length=100)
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    phones: list[str] | None = Field(default=None, max_length=3)
    email: str | None = Field(default=None, max_length=254)
    occupation: str | None = Field(default=None, max_length=100)
    education_level: Education | None = None
    income_band: Income | None = None
    address: dict[str, Any] | None = None


class LinkIn(BaseModel):
    guardian_id: uuid.UUID | None = None
    guardian: GuardianIn | None = None
    relation: Relation
    is_primary: bool = False
    can_collect: bool = True
    gets_messages: bool = True
    gets_fee_messages: bool = False
    lives_with: bool = True
    restriction: str | None = Field(default=None, min_length=5, max_length=300)


class LinkPatch(BaseModel):
    relation: Relation | None = None
    is_primary: bool | None = None
    can_collect: bool | None = None
    gets_messages: bool | None = None
    gets_fee_messages: bool | None = None
    lives_with: bool | None = None
    restriction: str | None = Field(default=None, max_length=300)
    clear_restriction: bool = False


class DocumentDecision(BaseModel):
    status: Literal["verified", "rejected"]
    note: str | None = Field(default=None, max_length=300)


class ConsentIn(BaseModel):
    purpose: Literal["apaar", "photo_public", "third_party_sharing", "marketing", "whatsapp"]
    given: bool
    method: Literal["paper", "app", "in_person"] = "in_person"
    guardian_id: uuid.UUID | None = None
    note: str | None = Field(default=None, max_length=300)
    # A paper form needs one of these: the scan uploaded to /consents/proof, or where the
    # signed form is kept (a file number, a cupboard).
    proof_document_id: uuid.UUID | None = None
    paper_kept_at: str | None = Field(default=None, max_length=200)


class Qualification(BaseModel):
    degree: str = Field(max_length=80)
    subject: str | None = Field(default=None, max_length=80)
    institution: str | None = Field(default=None, max_length=150)
    year: int | None = Field(default=None, ge=1950, le=2100)


Employment = Literal["permanent", "probation", "contract", "part_time", "visiting"]


class StaffIn(BaseModel):
    account_id: uuid.UUID
    designation: str = Field(min_length=2, max_length=80)
    department: str | None = Field(default=None, max_length=80)
    main_school_id: uuid.UUID
    joined_on: date
    employment_type: Employment = "permanent"
    qualifications: list[Qualification] = Field(default=[], max_length=10)
    can_teach: list[str] = Field(default=[], max_length=20)
    employee_code: str | None = Field(default=None, max_length=40)


class StaffPatch(BaseModel):
    designation: str | None = Field(default=None, min_length=2, max_length=80)
    department: str | None = Field(default=None, max_length=80)
    main_school_id: uuid.UUID | None = None
    employment_type: Employment | None = None
    qualifications: list[Qualification] | None = Field(default=None, max_length=10)
    can_teach: list[str] | None = Field(default=None, max_length=20)


CheckKind = Literal["police_verification", "psychometric", "medical", "reference"]


class CheckIn(BaseModel):
    kind: CheckKind
    done_on: date
    valid_until: date | None = None
    result: Literal["clear", "concern", "pending"]
    reference: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=300)


class LeaveIn(BaseModel):
    on: date
    reason: str = Field(min_length=3, max_length=200)


class StudentLeaveIn(BaseModel):
    on: date
    reason: str = Field(min_length=3, max_length=200)
    kind: Literal["transfer", "dropout", "relocation", "other"] = "transfer"


class TcIn(BaseModel):
    dues_cleared: bool = False  # used only where the fees module is off for the school
    dues_override_reason: str | None = Field(default=None, min_length=10, max_length=300)
    reason_for_leaving: str | None = Field(default=None, max_length=200)
    conduct: str = Field(default="Good", max_length=60)
    qualified_for_promotion: Literal["yes", "no", "not_applicable"] = "not_applicable"
    games_and_activities: str | None = Field(default=None, max_length=200)
    remarks: str | None = Field(default=None, max_length=300)
    applied_on: date | None = None


class TcCancelIn(BaseModel):
    reason: str = Field(min_length=10, max_length=300)
    reissue: bool = True


class PromoteIn(BaseModel):
    # Leave it out for a dry run before the rollover; the year's rollover is used if done.
    to_year_id: uuid.UUID | None = None
    dry_run: bool = True
    detain: list[uuid.UUID] = Field(default=[], max_length=2000)  # enrolment ids
    # Pupils whose published result is a fail, promoted by staff's choice (enrolment ids).
    promote_anyway: list[uuid.UUID] = Field(default=[], max_length=2000)
    # This year's classes whose pupils leave the school (besides the school's last class).
    leaving_class_ids: list[uuid.UUID] = Field(default=[], max_length=100)
    # Needed to run before the year's last month.
    early_reason: str | None = Field(default=None, min_length=10, max_length=300)
