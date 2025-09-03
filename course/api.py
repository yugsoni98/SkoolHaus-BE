import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from core.utils import verify_password
from core.decorators import authenticate_request
from course.db import get_db
from course.schemas import AddCourseSchema, CourseResponseSchema, SectionSchema, SectionResponseSchema
from course.models import Course, Section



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
        add_course = Course(name=course_name, institute_id=ins_id, created_by=current_user.id, updated_by=current_user.id, status=1)
        db.add(add_course)
        db.commit()
        db.refresh(add_course)
        return JSONResponse(status_code=201, content={"message": "Course created successfully"})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})

@course_router.get('/get', response_model=list[CourseResponseSchema])
@authenticate_request
def get_courses(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        ins_id = current_user.institute_id
        courses = db.query(Course).filter(Course.institute_id == ins_id, Course.status == 1).all()
        all_data = []
        for course in courses:
            all_data.append({
                "id": course.id,
                "name": course.name,
                "created_by": course.created_by,
                "updated_by": course.updated_by,
                "status": course.status,
                "created_at": course.created_at,
                "updated_at": course.updated_at
            })
        return all_data
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})

@course_router.post('/add_section')
@authenticate_request
def add_section(request: Request, section: SectionSchema, db: Session = Depends(get_db), current_user=None):
    try:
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
            sec.name = section.name.upper()
            sec.updated_by = current_user.id
            db.add(sec)
            db.commit()
            db.refresh(sec)
            return JSONResponse(status_code=200, content={"message": "Section updated successfully", "section": sec})

        new_section = Section(
            name=section.name.upper(),
            created_by=current_user.id,
            updated_by=current_user.id,
            institute_id=ins_id,
            status=1
        )
        db.add(new_section)
        db.commit()
        db.refresh(new_section)
        return JSONResponse(status_code=201, content={"message": "Section created successfully", "section": new_section})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})