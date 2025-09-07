from datetime import datetime, date
from pydantic import BaseModel
from typing import List, Optional

class AddAcademicYearRequest(BaseModel):
    id : int | None
    start_date: date
    end_date: date
    status: int | None

class AcademicYearResponse(BaseModel):
    id: int
    name: str
    start_date: date
    end_date: date
    status: int
    institute_id: int
    created_at: datetime
    updated_at: datetime
    created_by: int
    updated_by: int

class ChangeAcademicYearRequest(BaseModel):
    id: int