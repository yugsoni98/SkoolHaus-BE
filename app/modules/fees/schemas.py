import uuid
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from app.core.text import Clean
from app.modules.platform.profile import translatable

HeadKind = Literal[
    "tuition", "admission", "development", "transport", "exam", "activity", "hostel", "other"
]


class HeadIn(BaseModel):
    school_id: uuid.UUID
    code: str = Field(pattern=r"^[A-Z0-9_]{2,20}$")
    name: dict[str, str]
    kind: HeadKind
    refundable: bool = False
    one_time: bool = False
    taxable: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class HeadPatch(BaseModel):
    name: dict[str, str] | None = None
    active: bool | None = None


class LineIn(BaseModel):
    head_id: uuid.UUID
    amount: int = Field(ge=0, le=10_000_000_00)  # paise


class InstalmentIn(BaseModel):
    """An instalment's share is a whole percent (all of them adding up to 100), or a weight
    against the others (1 each for equal months, which a percent can't split exactly)."""

    label: str = Field(min_length=1, max_length=60)
    due_on: date
    percent: int | None = Field(default=None, ge=0, le=100)
    weight: int | None = Field(default=None, ge=1, le=1000)


class LateRuleIn(BaseModel):
    grace_days: int = Field(default=0, ge=0, le=90)
    kind: Literal["flat", "per_day"]
    amount: int = Field(ge=0, le=100_000_00)
    cap: int = Field(ge=0, le=1_000_000_00)


class StructureIn(BaseModel):
    year_id: uuid.UUID
    name: Annotated[str, Clean, Field(min_length=3, max_length=80)]
    grade_levels: list[str] = Field(min_length=1, max_length=15)
    lines: list[LineIn] = Field(min_length=1, max_length=30)
    instalments: list[InstalmentIn] = Field(min_length=1, max_length=12)
    late_fee: LateRuleIn | None = None


class ApproveIn(BaseModel):
    approval_reference: str = Field(min_length=3, max_length=120)
    approved_on: date | None = None


class ConcessionIn(BaseModel):
    school_id: uuid.UUID
    code: str = Field(pattern=r"^[A-Z0-9_]{2,20}$")
    name: Annotated[str, Clean, Field(min_length=2, max_length=80)]
    kind: Literal["percent", "amount"]
    value: int = Field(ge=0)
    head_kinds: list[HeadKind] = Field(min_length=1)
    needs_approval: bool = True


class StudentConcessionIn(BaseModel):
    student_id: uuid.UUID
    concession_id: uuid.UUID
    year_id: uuid.UUID
    reason: str = Field(min_length=5, max_length=300)


class DecideIn(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=300)
