import math
import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from academic_year.models import AcademicYear
from core.utils import build_full_name
from core.decorators import authenticate_request
from course.db import get_db
from course.schemas import *
from course.models import Course, Section
from users.models import Users



course_router = APIRouter()

@course_router.post("/create")
@authenticate_request
def create_course(request: Request, addCourse: AddCourseSchema, db: Session = Depends(get_db), current_user=None):
    try:
        if addCourse.id:
            course_name = addCourse.name.upper()
            ins_id = current_user.institute_id
            course = db.query(Course).filter(Course.id == addCourse.id, Course.institute_id == ins_id).first()
            if not course:
                return JSONResponse(status_code=404, content={"message": "Course not found"})
            if addCourse.status == 0:
                course.status = 0
                course.updated_by = current_user.id
                db.add(course)
                db.commit()
                return JSONResponse(status_code=200, content={"message": "Course deleted successfully"})
            course.name = course_name
            course.updated_by = current_user.id
            db.add(course)
            db.commit()
            db.refresh(course)
            return JSONResponse(status_code=200, content={"message": "Course updated successfully"})
        course_name = addCourse.name.upper()
        ins_id = current_user.institute_id
        add_course = Course(name=course_name, institute_id=ins_id, created_by=current_user.id, updated_by=current_user.id, status=1, academic_year=current_user.academic_year)
        db.add(add_course)
        db.commit()
        db.refresh(add_course)
        return JSONResponse(status_code=201, content={"message": "Course created successfully"})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})

@course_router.post('/get_course', response_model=CourseListResponse)
@authenticate_request
def get_courses(
    request: Request,
    courseReq: CourseGetSchema,
    db: Session = Depends(get_db),
    current_user=None,
):
    try:
        page_no = courseReq.page
        page_limit = courseReq.limit
        ins_id = current_user.institute_id

        query = (
            db.query(Course)
            .filter(
                Course.institute_id == ins_id,
                Course.status == 1,
                Course.academic_year == current_user.academic_year,
            )
        )

        total_course = query.count()
        courses = (
            query.offset((page_no - 1) * page_limit)
            .limit(page_limit)
            .all()
        )

        all_user_ids = {
            course.created_by for course in courses
        }.union({course.updated_by for course in courses})
        all_ac_year_ids = {course.academic_year for course in courses}
        ac_map = {ac.id: ac.name for ac in db.query(AcademicYear.id, AcademicYear.name).filter(AcademicYear.id.in_(all_ac_year_ids)).all()}

        user_map = {
            user.id: {
                "first_name": user.first_name,
                "middle_name": user.middle_name,
                "last_name": user.last_name,
            }
            for user in db.query(
                Users.id, Users.first_name, Users.middle_name, Users.last_name
            )
            .filter(Users.id.in_(all_user_ids))
            .all()
        }

        all_data = []
        for course in courses:
            created_by_name = build_full_name(user_map.get(course.created_by))
            updated_by_name = build_full_name(user_map.get(course.updated_by))
            academic_year_name = ac_map.get(course.academic_year)

            all_data.append(
                {
                    "id": course.id,
                    "name": course.name,
                    "created_by": created_by_name,
                    "updated_by": updated_by_name,
                    "status": course.status,
                    "created_at": str(course.created_at),
                    "updated_at": str(course.updated_at),
                    "academic_year_id": course.academic_year,
                    "academic_year_name": academic_year_name
                }
            )

        return JSONResponse(
            status_code=200,
            content={"total": math.ceil(total_course / page_limit), "courses": all_data},
        )

    except Exception as e:
        traceback.print_exc()
        return JSONResponse(
            status_code=500,
            content={"message": "Internal Server Error", "error": str(e)},
        )
@course_router.post('/add_section')
@authenticate_request
def add_section(request: Request, section: AddSectionSchema, db: Session = Depends(get_db), current_user=None):
    try:
        course_id = section.course_id
        course_ids_set = set(course_id)
        if len(course_id) == 0:
            return JSONResponse(status_code=400, content={"message": "Course is required"})
        
        ins_id = current_user.institute_id
        if section.id:
            sec = db.query(Section).filter(Section.id == section.id, Section.institute_id == ins_id).first()
            if not sec:
                return JSONResponse(status_code=404, content={"message": "Section not found"})
            if section.status == 0:
                sec.status = 0
                sec.updated_by = current_user.id
                sec.course_id = course_id[0]
                db.add(sec)
                db.commit()
                return JSONResponse(status_code=200, content={"message": "Section deleted successfully"})
            sec.name = section.name.upper()
            sec.updated_by = current_user.id
            db.add(sec)
            db.commit()
            db.refresh(sec)
            return JSONResponse(status_code=200, content={"message": "Section updated successfully", "section": sec})

        existing_courses = db.query(Course.id).filter(Course.id.in_(course_ids_set), Course.institute_id == ins_id, Course.status == 1).scalars().all()
        missing_id = course_ids_set - set(existing_courses)

        if missing_id:
            return JSONResponse(status_code=404, content={"message": "Courses not found", "missing_ids": list(missing_id)})

        for course in course_ids_set:
            new_section = Section(
                name=section.name.upper(),
                created_by=current_user.id,
                updated_by=current_user.id,
                institute_id=ins_id,
                academic_year=current_user.academic_year,
                course_id=course,
                status=1
            )
            db.add(new_section)
        db.commit()
        return JSONResponse(status_code=201, content={"message": "Section created successfully", "section": new_section})
    except Exception as e:
        db.rollback()
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})