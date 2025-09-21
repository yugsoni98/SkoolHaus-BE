import math
import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from academic_year.models import AcademicYear
from core.utils import build_full_name, student_role_id
from core.decorators import authenticate_request
from course.db import get_db
from course.schemas import *
from course.models import Course, Section
from users.models import Users, Students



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
    courseReq: PaginationGetSchema,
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

        all_course_list = [course.id for course in courses]
        # Build a map of course_id -> student_count using aggregation
        student_count_rows = (
            db.query(Students.class_id, func.count(Students.id))
            .filter(
                Students.class_id.in_(all_course_list),
                Students.status == 1,
                Students.institute_id == ins_id,
            )
            .group_by(Students.class_id)
            .all()
        )
        student_count_map = {course_id: count for course_id, count in student_count_rows}

        # Build a map of course_id -> sections count using aggregation
        section_count_rows = (
            db.query(Section.course_id, func.count(Section.id))
            .filter(
                Section.course_id.in_(all_course_list),
                Section.status == 1,
                Section.institute_id == ins_id,
                Section.academic_year == current_user.academic_year,
            )
            .group_by(Section.course_id)
            .all()
        )
        section_count_map = {course_id: count for course_id, count in section_count_rows}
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
                        "academic_year_name": academic_year_name,
                        "student_count": int(student_count_map.get(course.id, 0)),
                        "section_count": int(section_count_map.get(course.id, 0)),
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
    
@course_router.get('/course_dd')
@authenticate_request
def course_dd(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        ins_id = current_user.institute_id
        courses = db.query(Course).filter(Course.institute_id == ins_id, Course.status == 1, Course.academic_year == current_user.academic_year).all()
        all_data = [{"id": course.id, "name": course.name} for course in courses]
        return JSONResponse(status_code=200, content={"courses": all_data})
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
        course_id = section.courses
        course_ids_set = set(course_id)
        if len(course_id) == 0:
            return JSONResponse(status_code=400, content={"message": "Class is required"})
        if section.capacity is None or section.capacity <= 0:
            return JSONResponse(status_code=400, content={"message": "Capacity must be greater than 0"})
        ins_id = current_user.institute_id
        if section.id:
            sec = db.query(Section).filter(Section.id == section.id, Section.institute_id == ins_id).first()
            if not sec:
                return JSONResponse(status_code=404, content={"message": "Section not found"})
            if section.status == 0:
                sec.status = 0
                sec.updated_by = current_user.id
                
                db.add(sec)
                db.commit()
                return JSONResponse(status_code=200, content={"message": "Section deleted successfully"})

            name_already_exists = db.query(Section).filter(Section.name == section.name.upper(), Section.course_id == course_id[0], Section.id != section.id, Section.institute_id == ins_id, Section.status.in_([1, 2])).first()
            if name_already_exists:
                return JSONResponse(status_code=400, content={"message": "Class already has a section with the name {}".format(section.name)})
            sec.name = section.name.upper()
            sec.course_id = course_id[0]
            sec.capacity = section.capacity
            sec.status = section.status
            sec.updated_by = current_user.id
            db.add(sec)
            db.commit()
            db.refresh(sec)
            return JSONResponse(status_code=200, content={"message": "Section updated successfully"})

        # existing_courses = db.query(Course.id).filter(Course.id.in_(course_ids_set), Course.institute_id == ins_id, Course.status == 1).scalars().all()

        existing_courses = db.execute(
            select(Course.id, Course.name).where(
                Course.id.in_(course_ids_set),
                Course.institute_id == ins_id,
                Course.status == 1
            )
        ).all()
        existing_courses_id = {course.id for course in existing_courses}
        missing_id = course_ids_set - set(existing_courses_id)
        course_name_dict = {course.id: course.name for course in existing_courses}
        if missing_id:
            return JSONResponse(status_code=404, content={"message": "Class not found", "missing_ids": list(missing_id)})
        section_already_exists = db.query(Section).filter(Section.name == section.name.upper(), Section.course_id.in_(course_ids_set), Section.institute_id == ins_id, Section.status == 1).first()
        
        if section_already_exists:
            course_name = course_name_dict.get(section_already_exists.course_id)
            if not course_name:
                course_name = db.execute(select(Course.name).where(Course.id == section_already_exists.course_id)).scalar_one_or_none()
            return JSONResponse(status_code=400, content={"message": "Class {} already has a section with the name {}".format(course_name, section.name)})
        for course in course_ids_set:
            new_section = Section(
                name=section.name.upper(),
                created_by=current_user.id,
                updated_by=current_user.id,
                institute_id=ins_id,
                academic_year=current_user.academic_year,
                capacity=section.capacity,
                course_id=course,
                status=1
            )
            db.add(new_section)
        db.commit()
        return JSONResponse(status_code=201, content={"message": "Section created successfully"})
    except Exception as e:
        db.rollback()
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})
    

@course_router.post('/get_section', response_model=SectionListResponse)
@authenticate_request
async def get_sections(request: Request, sectionReq: PaginationGetSchema, db: Session = Depends(get_db), current_user=None):
    try:
        page_no = sectionReq.page
        page_limit = sectionReq.limit
        ins_id = current_user.institute_id
        if page_limit == -1:
            sections = db.query(Section).filter(Section.institute_id == ins_id, Section.status.in_([1, 2]), Section.academic_year == current_user.academic_year).all()
            total_section = len(sections)
        else:

            query = (
                db.query(Section)
                .filter(
                    Section.institute_id == ins_id,
                    Section.status.in_([1, 2]),
                    Section.academic_year == current_user.academic_year,
                )
            )

            total_section = query.count()
            sections = (
                query.offset((page_no - 1) * page_limit)
                .limit(page_limit)
                .all()
            )

        all_user_ids = {
            section.created_by for section in sections
        }.union({section.updated_by for section in sections})
        all_ac_year_ids = {section.academic_year for section in sections}
        all_course_ids = {section.course_id for section in sections}
        all_section_ids = {section.id for section in sections}

        ac_map = {ac.id: ac.name for ac in db.query(AcademicYear.id, AcademicYear.name).filter(AcademicYear.id.in_(all_ac_year_ids)).all()}

        course_map = {course.id: course.name for course in db.query(Course.id, Course.name).filter(Course.id.in_(all_course_ids)).all()}
        student_count_rows = (
            db.query(Students.section_id, func.count(Students.id))
            .filter(
                Students.section_id.in_(all_section_ids),
                Students.status == 1,
                Students.institute_id == ins_id,
            )
            .group_by(Students.section_id)
            .all()
        )
        student_count_map = {section_id: count for section_id, count in student_count_rows} 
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
        for section in sections:
            created_by_name = build_full_name(user_map.get(section.created_by))
            updated_by_name = build_full_name(user_map.get(section.updated_by))
            academic_year_name = ac_map.get(section.academic_year)
            course_name = course_map.get(section.course_id)

            all_data.append(
                {
                    "id": section.id,
                    "name": section.name,
                    "created_by": section.created_by,
                    "created_by_name": created_by_name,
                    "updated_by": section.updated_by,
                    "updated_by_name": updated_by_name,
                    "institute_id": section.institute_id,
                    "status": section.status,
                    "created_at": str(section.created_at),
                    "updated_at": str(section.updated_at),
                    "academic_year_id": section.academic_year,
                    "academic_year_name": academic_year_name,
                    "course_id": section.course_id,
                    "course_name": course_name,
                    "capacity": section.capacity,
                    "student_count": int(student_count_map.get(section.id, 0))
                }
            )
        return JSONResponse(status_code=200, content={"data": all_data, "total": math.ceil(total_section / page_limit)})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})