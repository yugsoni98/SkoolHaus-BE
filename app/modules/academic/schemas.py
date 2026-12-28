import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.platform.profile import translatable


class YearIn(BaseModel):
    school_id: uuid.UUID
    name: str | None = Field(default=None, max_length=20)
    start_date: date | None = None
    end_date: date | None = None
    board: Literal["cbse", "cisce", "state", "ib", "cambridge", "nios", "other"] | None = None
    with_terms: bool = True
    early_start_reason: str | None = Field(default=None, min_length=10, max_length=300)


class YearPatch(BaseModel):
    name: str | None = Field(default=None, max_length=20)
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
