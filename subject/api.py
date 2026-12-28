"""
Subject API — Subjects per course/section within an academic year.

All endpoints are async.
subject_type values:
    0 = Mandatory for entire Course (all sections)
    1 = Mandatory for specific Section
    2 = Optional for specific Section
    3 = Elective
"""

import traceback
from fastapi import APIRouter, Request, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.decorators import authenticate_request
from subject.models import Subject
from subject.schemas import AddSubjectSchema
from course.models import Course, Section

subject_router = APIRouter()


@subject_router.post("/add_subjects/")
@authenticate_request
async def add_subject(subject: AddSubjectSchema, request: Request, db: Session = Depends(get_db), current_user=None):
    """
    Add a subject to one or more courses.
    - For mandatory subject types (0,1): one Subject row per course (section_id=0).
    - For optional/elective types (2,3): one Subject row per section.
    """
    try:
        if subject.subject_type not in [0, 1, 2, 3]:
            return JSONResponse(status_code=400, content={"message": "Invalid subject type. Must be 0, 1, 2, or 3."})

        all_course_ids = [c.course_id for c in subject.course]
        courses_db = (
            db.query(Course.id, Course.name)
            .filter(Course.id.in_(all_course_ids), Course.status == 1, Course.institute_id == current_user.institute_id)
            .all()
        )
        course_map = {c.id: c.name for c in courses_db}
        missing_courses = set(all_course_ids) - set(course_map)
        if missing_courses:
            return JSONResponse(status_code=400, content={"message": "Some courses are invalid", "missing_courses": list(missing_courses)})

        sections_db = (
            db.query(Section.id, Section.course_id, Section.name)
            .filter(Section.course_id.in_(all_course_ids), Section.status == 1, Section.institute_id == current_user.institute_id)
            .all()
        )
        section_map: dict = {}
        section_name_map = {}
        for sec in sections_db:
            section_map.setdefault(sec.course_id, []).append(sec.id)
            section_name_map[sec.id] = sec.name

        subject_name = str(subject.name).capitalize()
        subject_code = str(subject.code).upper() if subject.code else None

        for course_entry in subject.course:
            course_id = course_entry.course_id

            if subject.subject_type in [0, 1]:
                # Mandatory — one entry per course, no section binding
                db.add(Subject(
                    name=subject_name,
                    code=subject_code,
                    subject_type=subject.subject_type,
                    course_id=course_id,
                    section_id=0,
                    institute_id=current_user.institute_id,
                    academic_year=current_user.academic_year,
                    status=1,
                    created_by=current_user.id,
                    updated_by=current_user.id,
                ))
            else:
                # Optional/Elective — one entry per section
                section_ids = course_entry.sections
                if not section_ids:
                    continue
                for sec_id in section_ids:
                    if sec_id not in section_map.get(course_id, []):
                        return JSONResponse(
                            status_code=400,
                            content={"message": f"Section {section_name_map.get(sec_id, sec_id)} is not valid for Course {course_map.get(course_id, course_id)}"},
                        )
                    db.add(Subject(
                        name=subject_name,
                        code=subject_code,
                        subject_type=subject.subject_type,
                        course_id=course_id,
                        section_id=sec_id,
                        institute_id=current_user.institute_id,
                        academic_year=current_user.academic_year,
                        status=1,
                        created_by=current_user.id,
                        updated_by=current_user.id,
                    ))

        db.commit()
        return JSONResponse(status_code=201, content={"message": "Subjects added successfully"})

    except Exception as e:
        db.rollback()
        print(traceback.format_exc())
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})