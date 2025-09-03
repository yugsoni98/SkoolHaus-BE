import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from core.utils import verify_password
from core.decorators import authenticate_request
from course.db import get_db
from course.schemas import AddCourseSchema
from course.models import Course



course_router = APIRouter()

@course_router.post("/create")
@authenticate_request
def create_course(request: Request, addCourse: AddCourseSchema, db: Session = Depends(get_db), current_user=None):
    try:
        if addCourse.id:
            #UPDATE COURSE HERE>>>>>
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
        raise HTTPException(status_code=500, detail="Internal Server Error")