from pydantic import BaseModel


class SubjectSectionSchema(BaseModel):
    section_id: int

class SubjectCourseSchema(BaseModel):
    course_id: int
    sections: list[SubjectSectionSchema] = []

class AddSubjectSchema(BaseModel):
    name: str
    code: str
    subject_type: int       #0 mandatory theory, 1 mandatory practical, 2 optional theory, 3 optional practical
    course: list[SubjectCourseSchema]
