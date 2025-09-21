from fastapi import APIRouter, Request, Depends
from fastapi.responses import JSONResponse
from requests import Session
from core.decorators import authenticate_request
from subject.db import get_db
from subject.models import Subject
from subject.schemas import AddSubjectSchema
from course.models import Course, Section


subject_router = APIRouter()



@subject_router.post("/add_subjects/")
@authenticate_request
async def add_subject(subject: AddSubjectSchema, request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        subject_type = subject.subject_type
        if subject_type not in [0, 1, 2, 3]:
            return JSONResponse(status_code=400, content={"message": "Invalid subject type"})
        all_courses = subject.course
        all_course_ids = [course.course_id for course in all_courses]
        all_course_db = db.select(Course.id, Course.name).filter(Course.id.in_(all_course_ids), Course.status == 1, Course.institute_id == current_user.institute_id).all()
        all_course_map = {course.id: course.name for course in all_course_db}
        missing_courses = set(all_course_ids) - set(all_course_map.keys())
        if missing_courses:
            return JSONResponse(status_code=400, content={"message": "Some courses are not valid", "missing_courses": list(missing_courses)})
        all_sections_db = db.select(Section.id, Section.course_id, Section.name).filter(Section.course_id.in_(all_course_db), Section.status == 1, Section.institute_id == current_user.institute_id).scalars().all()
        all_section_map = {}
        all_section_name_map = {}
        for section in all_sections_db:
            if section.course_id not in all_section_map:
                all_section_map[section.course_id] = []
            all_section_name_map[section.id] = section.name
            all_section_map[section.course_id].append(section.id)
        subject_name = str(subject.subject_name).capitalize()
        for coursed in all_courses:
            course_id = coursed.course_id

            #IF SUBJECT IS OPTIONAL
            if subject_type not in [0, 1]:
                section_id_list = coursed.sections
                if len(section_id_list) == 0:
                    continue
                for sec in section_id_list:
                    if sec not in all_section_map.get(course_id, []):
                        return JSONResponse(status_code=400, content={"message": f"Section {all_section_name_map.get(sec,'')} is not valid for Course {all_course_map.get(course_id,'')}"})

                    subject_obj = Subject(
                        name=subject_name,
                        subject_type=subject_type,
                        course_id=course_id,
                        section_id=sec,
                        institute_id=current_user.institute_id,
                        academic_year=current_user.academic_year,
                        status=1,
                        created_by=current_user.id
                    )
                    db.add(subject_obj)
            #IF SUBJECT IS MANDATORY
            else:
                subject_obj = Subject(
                    name=subject_name,
                    subject_type=subject_type,
                    course_id=course_id,
                    section_id=0,
                    institute_id=current_user.institute_id,
                    academic_year=current_user.academic_year,
                    status=1,
                    created_by=current_user.id
                )
                db.add(subject_obj)
        db.commit()
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})