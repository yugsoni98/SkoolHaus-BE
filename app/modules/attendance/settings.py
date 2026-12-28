from pydantic import BaseModel, Field


class AttendanceSettings(BaseModel):
    mode: str = Field("daily", pattern="^(daily|period)$")
    periods_per_day: int = Field(8, ge=1, le=16)
    edit_window_hours: int = Field(48, ge=0, le=24 * 30)
    late_counts_present: bool = True
    minimum_percent: int = Field(75, ge=0, le=100)
    absence_alert: bool = True
    staff_day_starts: str = Field("09:00", pattern=r"^\d{2}:\d{2}$")
    staff_half_day_hours: float = Field(4.0, ge=0, le=12)
