from pydantic import BaseModel, Field


class TimetableSettings(BaseModel):
    max_periods_per_day: int = Field(6, ge=1, le=16)
    max_in_a_row: int = Field(3, ge=1, le=16)
    max_same_subject_per_day: int = Field(2, ge=1, le=16)
    tries: int = Field(6, ge=1, le=50)
