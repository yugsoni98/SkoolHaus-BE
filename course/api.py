"""
Course API — Courses and Sections per institute and academic year.

All endpoints are async. Pagination supported for list endpoints.
"""

import math
import traceback
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from academic_year.models import AcademicYear
from core.database import get_db
from core.decorators import authenticate_request
from core.utils import build_full_name, student_role_id
from course.schemas import AddCourseSchema, PaginationGetSchema, SectionDropDownReqSchema, AddSectionSchema
from course.models import Course, Section
from users.models import Users, Students

course_router = APIRouter()


@course_router.post("/create")
@authenticate_request
async def create_course(request: Request, addCourse: AddCourseSchema, db: Session = Depends(get_db), current_user=None):
    """Create or update a course (class/grade) within the current academic year."""
    try:
        ins_id = current_user.institute_id
        course_name = addCourse.name.upper()

        if addCourse.id:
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
            return JSONResponse(status_code=200, content={"message": "Course updated successfully"})

        new_course = Course(
            name=course_name,
            institute_id=ins_id,
            created_by=current_user.id,
            updated_by=current_user.id,
            status=1,
            academic_year=current_user.academic_year,
        )
        db.add(new_course)
        db.commit()
        return JSONResponse(status_code=201, content={"message": "Course created successfully"})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@course_router.post("/get_course")
@authenticate_request
async def get_courses(
    request: Request,
    courseReq: PaginationGetSchema,
    db: Session = Depends(get_db),
    current_user=None,
):
    """Paginated list of courses for the current academic year."""
    try:
        page_no = courseReq.page
        page_limit = courseReq.limit
        ins_id = current_user.institute_id

        query = db.query(Course).filter(
            Course.institute_id == ins_id,
            Course.status == 1,
            Course.academic_year == current_user.academic_year,
        )

        total_course = query.count()
        courses = query.offset((page_no - 1) * page_limit).limit(page_limit).all()

        course_ids = [c.id for c in courses]
        all_user_ids = {c.created_by for c in courses} | {c.updated_by for c in courses}
        ac_year_ids = {c.academic_year for c in courses}

        ac_map = {ac.id: ac.name for ac in db.query(AcademicYear.id, AcademicYear.name).filter(AcademicYear.id.in_(ac_year_ids)).all()}
        user_map = {
            u.id: {"first_name": u.first_name, "middle_name": u.middle_name, "last_name": u.last_name}
            for u in db.query(Users.id, Users.first_name, Users.middle_name, Users.last_name).filter(Users.id.in_(all_user_ids)).all()
        }
        student_count_map = dict(
            db.query(Students.class_id, func.count(Students.id))
            .filter(Students.class_id.in_(course_ids), Students.status == 1, Students.institute_id == ins_id)
            .group_by(Students.class_id)
            .all()
        )
        section_count_map = dict(
            db.query(Section.course_id, func.count(Section.id))
            .filter(Section.course_id.in_(course_ids), Section.status == 1, Section.institute_id == ins_id, Section.academic_year == current_user.academic_year)
            .group_by(Section.course_id)
            .all()
        )

        data = [
            {
                "id": c.id,
                "name": c.name,
                "created_by": build_full_name(user_map.get(c.created_by)),
                "updated_by": build_full_name(user_map.get(c.updated_by)),
                "status": c.status,
                "created_at": str(c.created_at),
                "updated_at": str(c.updated_at),
                "academic_year_id": c.academic_year,
                "academic_year_name": ac_map.get(c.academic_year),
                "student_count": int(student_count_map.get(c.id, 0)),
                "section_count": int(section_count_map.get(c.id, 0)),
            }
            for c in courses
        ]

        return JSONResponse(
            status_code=200,
            content={"total": math.ceil(total_course / page_limit), "courses": data},
        )
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@course_router.get("/course_dd")
@authenticate_request
async def course_dd(request: Request, db: Session = Depends(get_db), current_user=None):
    """Dropdown list of all active courses for the current academic year."""
    try:
        courses = db.query(Course).filter(
            Course.institute_id == current_user.institute_id,
            Course.status == 1,
            Course.academic_year == current_user.academic_year,
        ).all()
        return JSONResponse(status_code=200, content={"courses": [{"id": c.id, "name": c.name} for c in courses]})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@course_router.post("/section_dd")
@authenticate_request
async def section_dd(request: Request, sectionReq: SectionDropDownReqSchema, db: Session = Depends(get_db), current_user=None):
    """Dropdown list of sections, optionally filtered by course IDs."""
    try:
        course_ids = sectionReq.course_ids or []
        query = db.query(Section).filter(
            Section.status == 1,
            Section.institute_id == current_user.institute_id,
            Section.academic_year == current_user.academic_year,
        )
        if course_ids:
            query = query.filter(Section.course_id.in_(course_ids))
        sections = query.all()

        all_course_ids = course_ids or {s.course_id for s in sections}
        course_map = {c.id: c.name for c in db.query(Course.id, Course.name).filter(Course.id.in_(all_course_ids)).all()}

        return {
            "message": "Success",
            "all_sections": [
                {
                    "id": s.id,
                    "name": s.name,
                    "course_id": s.course_id,
                    "course_name": course_map.get(s.course_id, ""),
                    "capacity": s.capacity,
                }
                for s in sections
            ],
        }
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@course_router.post("/add_section")
@authenticate_request
async def add_section(request: Request, section: AddSectionSchema, db: Session = Depends(get_db), current_user=None):
    """Create or update a section within one or more courses."""
    try:
        ins_id = current_user.institute_id
        course_ids_list = section.courses

        if not course_ids_list:
            return JSONResponse(status_code=400, content={"message": "Class is required"})
        if not section.capacity or section.capacity <= 0:
            return JSONResponse(status_code=400, content={"message": "Capacity must be greater than 0"})

        # Update existing section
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

            name_conflict = db.query(Section).filter(
                Section.name == section.name.upper(),
                Section.course_id == course_ids_list[0],
                Section.id != section.id,
                Section.institute_id == ins_id,
                Section.status.in_([1, 2]),
            ).first()
            if name_conflict:
                return JSONResponse(status_code=400, content={"message": f"Class already has a section named {section.name}"})

            sec.name = section.name.upper()
            sec.course_id = course_ids_list[0]
            sec.capacity = section.capacity
            sec.status = section.status
            sec.updated_by = current_user.id
            db.add(sec)
            db.commit()
            return JSONResponse(status_code=200, content={"message": "Section updated successfully"})

        # Validate courses exist
        course_ids_set = set(course_ids_list)
        existing_courses = db.execute(
            select(Course.id, Course.name).where(
                Course.id.in_(course_ids_set), Course.institute_id == ins_id, Course.status == 1
            )
        ).all()
        course_name_map = {c.id: c.name for c in existing_courses}
        missing = course_ids_set - set(course_name_map.keys())
        if missing:
            return JSONResponse(status_code=404, content={"message": "Class not found", "missing_ids": list(missing)})

        # Check name conflict across all courses
        conflict = db.query(Section).filter(
            Section.name == section.name.upper(),
            Section.course_id.in_(course_ids_set),
            Section.institute_id == ins_id,
            Section.status == 1,
        ).first()
        if conflict:
            return JSONResponse(
                status_code=400,
                content={"message": f"Class {course_name_map.get(conflict.course_id)} already has a section named {section.name}"},
            )

        for cid in course_ids_set:
            db.add(Section(
                name=section.name.upper(),
                created_by=current_user.id,
                updated_by=current_user.id,
                institute_id=ins_id,
                academic_year=current_user.academic_year,
                capacity=section.capacity,
                course_id=cid,
                status=1,
            ))
        db.commit()
        return JSONResponse(status_code=201, content={"message": "Section created successfully"})
    except Exception as e:
        db.rollback()
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})


@course_router.post("/get_section")
@authenticate_request
async def get_sections(request: Request, sectionReq: PaginationGetSchema, db: Session = Depends(get_db), current_user=None):
    """Paginated list of sections, or full list if limit=-1."""
    try:
        ins_id = current_user.institute_id
        page_no = sectionReq.page
        page_limit = sectionReq.limit

        query = db.query(Section).filter(
            Section.institute_id == ins_id,
            Section.status.in_([1, 2]),
            Section.academic_year == current_user.academic_year,
        )

        if page_limit == -1:
            sections = query.all()
            total_section = len(sections)
        else:
            total_section = query.count()
            sections = query.offset((page_no - 1) * page_limit).limit(page_limit).all()

        all_user_ids = {s.created_by for s in sections} | {s.updated_by for s in sections}
        ac_year_ids = {s.academic_year for s in sections}
        course_ids = {s.course_id for s in sections}
        section_ids = {s.id for s in sections}

        ac_map = {ac.id: ac.name for ac in db.query(AcademicYear.id, AcademicYear.name).filter(AcademicYear.id.in_(ac_year_ids)).all()}
        course_map = {c.id: c.name for c in db.query(Course.id, Course.name).filter(Course.id.in_(course_ids)).all()}
        user_map = {
            u.id: {"first_name": u.first_name, "middle_name": u.middle_name, "last_name": u.last_name}
            for u in db.query(Users.id, Users.first_name, Users.middle_name, Users.last_name).filter(Users.id.in_(all_user_ids)).all()
        }
        student_count_map = dict(
            db.query(Students.section_id, func.count(Students.id))
            .filter(Students.section_id.in_(section_ids), Students.status == 1, Students.institute_id == ins_id)
            .group_by(Students.section_id)
            .all()
        )

        data = [
            {
                "id": s.id,
                "name": s.name,
                "created_by": s.created_by,
                "created_by_name": build_full_name(user_map.get(s.created_by)),
                "updated_by": s.updated_by,
                "updated_by_name": build_full_name(user_map.get(s.updated_by)),
                "institute_id": s.institute_id,
                "status": s.status,
                "created_at": str(s.created_at),
                "updated_at": str(s.updated_at),
                "academic_year_id": s.academic_year,
                "academic_year_name": ac_map.get(s.academic_year),
                "course_id": s.course_id,
                "course_name": course_map.get(s.course_id),
                "capacity": s.capacity,
                "student_count": int(student_count_map.get(s.id, 0)),
            }
            for s in sections
        ]

        total_pages = math.ceil(total_section / page_limit) if page_limit > 0 else 1
        return JSONResponse(status_code=200, content={"data": data, "total": total_pages})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})