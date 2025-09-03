from datetime import datetime, date
from pydantic import BaseModel
from typing import List, Optional


class AddCourseSchema(BaseModel):
    id: int | None
    name: str
    status: int | None

class CourseResponseSchema(BaseModel):
    id: int
    name: str
    created_at: datetime
    updated_at: datetime
    created_by: int
    updated_by: int
    institute_id: int
    status: int

class SectionSchema(BaseModel):
    id: int | None
    name: str
    status: int | None

class SectionResponseSchema(BaseModel):
    id: int
    name: str
    created_at: datetime
    updated_at: datetime
    created_by: int
    updated_by: int
    institute_id: int
    status: int