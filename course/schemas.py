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
    created_by: str | None
    updated_by: str | None
    academic_year_id: int
    academic_year_name: str | None
    status: int

class CourseListResponse(BaseModel):
    total: int
    courses: List[CourseResponseSchema]

    model_config = {"from_attributes": True}

class CourseDropDownSchema(BaseModel):
    id: int
    name: str
class CourseDropDownResponseSchema(BaseModel):
    message: str
    courses: List[CourseDropDownSchema]

class PaginationGetSchema(BaseModel):
    page: int = 1
    limit: int = 10
    subtag: str | None

class AddSectionSchema(BaseModel):
    id: int | None
    name: str
    capacity: int | None = None
    status: int | None
    courses: List[int] = []

class SectionSchema(BaseModel):
    id: int
    name: str
    created_at: datetime
    updated_at: datetime
    created_by: int
    updated_by: int
    institute_id: int
    status: int
    academic_year_id: int
    academic_year_name: str | None
    course_id: int
    course_name: str | None
    capacity: int | None
    student_count: int | None

class SectionListResponse(BaseModel):
    message: str
    total: int
    sections: List[SectionSchema]

    model_config = {"from_attributes": True}

class SectionDropDownReqSchema(BaseModel):
    course_ids: Optional[List[int]] = None

class SectionDropDownSchema(BaseModel):
    id: int
    name: str

class SectionDropDownResponseSchema(BaseModel):
    course_id: int
    course_name: str
    sections: List[SectionDropDownSchema]

class SectionDropDownFinalResponseSchema(BaseModel):
    message: str
    all_sections: List[SectionDropDownResponseSchema]