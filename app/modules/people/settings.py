from typing import Literal

from pydantic import BaseModel, Field, field_validator


class PeopleSettings(BaseModel):
    """Read school value, then organisation value, then these defaults."""

    admission_number_pattern: str = "{short}/{year}/{seq:04d}"
    roll_number_order: Literal["first_name", "last_name", "admission_number", "gender_name"] = (
        "first_name"
    )
    tc_serial_pattern: str = "TC/{year}/{seq:04d}"
    employee_code_pattern: str = "{short}-E{seq:04d}"
    # Days the school gives itself to answer a family's data request.
    data_request_days: int = Field(30, ge=1, le=90)
    # The school's last class: its pupils pass out at the end-of-year promotion. Blank means
    # class 12. Other classes move up, or wait unplaced when next year has no class for them.
    last_class: str | None = Field(default=None, max_length=8)

    @field_validator("last_class")
    @classmethod
    def _grade(cls, v: str | None) -> str | None:
        from app.modules.platform.lists import GRADE_CODES

        if v is not None and v not in GRADE_CODES:
            raise ValueError("use a grade code such as 8, 10 or 12")
        return v

    @field_validator("admission_number_pattern", "tc_serial_pattern", "employee_code_pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        from app.core.files.sequences import format_number

        if "{seq" not in v:
            raise ValueError("the pattern needs {seq}")
        try:
            format_number(v, short="ABC", year=2027, seq=1)
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError("use only {short}, {year} and {seq}") from exc
        return v


class AdmissionsSettings(BaseModel):
    age_cutoff_month: int = Field(3, ge=1, le=12)
    age_cutoff_day: int = Field(31, ge=1, le=31)
    class_1_min_age: int = Field(6, ge=4, le=8)
    rte_percent: int = Field(25, ge=0, le=100)
    rte_rounding: Literal["up", "down", "nearest"] = "up"
    rte_entry_grades: list[str] = ["pp1", "1"]
    screening_from_grade: str = "9"  # no tests or interviews below this grade
    defect_days: int = Field(7, ge=1, le=60)
