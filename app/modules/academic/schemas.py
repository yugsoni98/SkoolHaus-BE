import uuid
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.text import Clean, CleanOrNone
from app.modules.platform.profile import translatable


class YearIn(BaseModel):
    school_id: uuid.UUID
    name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=20)
    start_date: date | None = None
    end_date: date | None = None
    board: Literal["cbse", "cisce", "state", "ib", "cambridge", "nios", "other"] | None = None
    with_terms: bool = True
    early_start_reason: str | None = Field(default=None, min_length=10, max_length=300)


class YearPatch(BaseModel):
    name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=20)
    start_date: date | None = None
    end_date: date | None = None


class TermOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: dict[str, str]
    kind: str
    position: int
    start_date: date
    end_date: date


class YearOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    school_id: uuid.UUID
    name: str
    start_date: date
    end_date: date
    status: str
    board: str | None
    terms: list[TermOut] = []


class TermIn(BaseModel):
    name: dict[str, str]
    kind: Literal["term", "semester", "quarter"] = "term"
    start_date: date
    end_date: date

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class TermPatch(BaseModel):
    name: dict[str, str] | None = None
    kind: Literal["term", "semester", "quarter"] | None = None
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class GradeLevelOut(BaseModel):
    code: str
    position: int
    stage: str
    default_name: str


CalendarKind = Literal["holiday", "vacation", "working_day", "exam_window", "event"]


class EntryIn(BaseModel):
    year_id: uuid.UUID
    kind: CalendarKind
    title: dict[str, str]
    start_date: date
    end_date: date | None = None
    class_ids: list[uuid.UUID] = []
    section_ids: list[uuid.UUID] = []
    repeats_yearly: bool = False
    note: str | None = Field(default=None, max_length=300)

    @field_validator("title")
    @classmethod
    def _title(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class EntryPatch(BaseModel):
    kind: CalendarKind | None = None
    title: dict[str, str] | None = None
    start_date: date | None = None
    end_date: date | None = None
    class_ids: list[uuid.UUID] | None = None
    section_ids: list[uuid.UUID] | None = None
    repeats_yearly: bool | None = None
    note: str | None = Field(default=None, max_length=300)

    @field_validator("title")
    @classmethod
    def _title(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class EntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    year_id: uuid.UUID
    kind: str
    title: dict[str, str]
    start_date: date
    end_date: date
    class_ids: list[uuid.UUID]
    section_ids: list[uuid.UUID]
    repeats_yearly: bool
    note: str | None


class ImportIn(BaseModel):
    year_id: uuid.UUID
    csv: str = Field(max_length=200_000)
    dry_run: bool = True


Board = Literal["", "cbse", "cisce", "state", "ib", "cambridge", "nios", "other"]


class ClassIn(BaseModel):
    year_id: uuid.UUID
    grade_level: str = Field(max_length=8)
    name: dict[str, str] | None = None
    board: Board = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class ClassPatch(BaseModel):
    name: dict[str, str] | None = None
    status: Literal["open", "closed"] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class PresetIn(BaseModel):
    year_id: uuid.UUID
    from_grade: str = "pp1"
    to_grade: str = "12"
    sections: int = Field(2, ge=1, le=10)
    letters: str = Field("ABCDEFGHIJ", pattern=r"^[A-Z]{1,10}$")
    naming: Literal["digits", "roman"] | None = None
    board: Board = ""


class SectionIn(BaseModel):
    class_id: uuid.UUID
    name: Annotated[str, Clean, Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9 _-]+$")]
    display_name: dict[str, str] | None = None
    normal_limit: int | None = Field(default=None, ge=1, le=80)
    hard_limit: int | None = Field(default=None, ge=1, le=80)
    stream_id: uuid.UUID | None = None
    medium: str | None = Field(default=None, max_length=8)
    room: str | None = Field(default=None, max_length=40)
    custom: dict[str, object] | None = None

    @field_validator("display_name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class SectionPatch(BaseModel):
    display_name: dict[str, str] | None = None
    normal_limit: int | None = Field(default=None, ge=1, le=80)
    hard_limit: int | None = Field(default=None, ge=1, le=80)
    stream_id: uuid.UUID | None = None
    medium: str | None = Field(default=None, max_length=8)
    room: str | None = Field(default=None, max_length=40)
    status: Literal["open", "closed"] | None = None
    custom: dict[str, object] | None = None

    @field_validator("display_name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class StreamIn(BaseModel):
    school_id: uuid.UUID
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")
    name: dict[str, str]

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class NamedPatch(BaseModel):
    name: dict[str, str] | None = None
    status: Literal["active", "retired"] | None = None
    colour: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class HouseIn(BaseModel):
    school_id: uuid.UUID
    name: dict[str, str]
    colour: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


SubjectKind = Literal["scholastic", "language", "co_scholastic", "skill", "activity"]


class SubjectIn(BaseModel):
    school_id: uuid.UUID | None = None  # empty: shared by every school of the organisation
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")
    board_code: str | None = Field(default=None, max_length=20)
    name: dict[str, str]
    kind: SubjectKind
    language_code: str | None = Field(default=None, max_length=8)

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class SubjectPatch(BaseModel):
    board_code: str | None = Field(default=None, max_length=20)
    name: dict[str, str] | None = None
    status: Literal["active", "retired"] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)


class SubjectPresetIn(BaseModel):
    school_id: uuid.UUID
    board: Literal["cbse", "cisce", "state"] | None = None


class GroupIn(BaseModel):
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")
    name: dict[str, str]
    min_choose: int = Field(ge=0, le=20)
    max_choose: int = Field(ge=0, le=20)
    weight_hint: dict[str, object] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class LineIn(BaseModel):
    subject_id: uuid.UUID
    requirement: Literal["compulsory", "elective"] = "compulsory"
    group_key: str | None = None
    language_slot: Literal["R1", "R2", "R3"] | None = None
    periods_per_week: int = Field(0, ge=0, le=20)
    assessed: Literal["marks", "grades", "none"] = "marks"
    section_ids: list[uuid.UUID] = []
    stream_ids: list[uuid.UUID] = []


class PlanIn(BaseModel):
    groups: list[GroupIn] = Field(default_factory=list, max_length=20)
    lines: list[LineIn] = Field(default_factory=list, max_length=40)
    allow_problems: bool = False


class AssignmentIn(BaseModel):
    section_id: uuid.UUID
    account_id: uuid.UUID
    subject_id: uuid.UUID | None = None
    kind: Literal["class_teacher", "subject_teacher", "co_teacher"]
    valid_from: date | None = None


class AssignmentPatch(BaseModel):
    valid_until: date


class RolloverIn(BaseModel):
    dry_run: bool = True
    start_date: date | None = None
    end_date: date | None = None
    name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=20)
    copy_teachers: bool = True
    skip_section_ids: list[uuid.UUID] = []
