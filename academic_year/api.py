import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from academic_year.models import *
from institute.models import Modules, RolePermission, SubModules
from users.models import Users
from academic_year.schemas import *
from academic_year.db import get_db
from core.decorators import authenticate_request
from typing import List
from datetime import datetime

router = APIRouter()

@router.post("/add_academic_year")
@authenticate_request
async def add_academic_year(request: Request, acadmic_year_req: AddAcademicYearRequest, db: Session = Depends(get_db), current_user=None):

    try:
        if acadmic_year_req.id:
            existing_acadmic_year = db.query(AcademicYear).filter(AcademicYear.id == acadmic_year_req.id).first()
            if not existing_acadmic_year:
                return JSONResponse(
                    status_code=404,
                    content={"message": "Academic year not found"}
                )
            if acadmic_year_req.status == 0:
                if acadmic_year_req.id == current_user.academic_year:
                    return JSONResponse(
                        status_code=400,
                        content={"message": "Cannot delete the current academic year"}
                    )
                existing_acadmic_year.status = 0
                db.add(existing_acadmic_year)
                db.commit()
                db.refresh(existing_acadmic_year)
                return {"message": "Academic year deleted successfully", "data": existing_acadmic_year}
            
            if existing_acadmic_year.start_date > acadmic_year_req.end_date:
                return JSONResponse(
                    status_code=400,
                    content={"message": "Start date cannot be after end date"}
                )
            existing_acadmic_year.end_date = acadmic_year_req.end_date
            academic_name = f"{existing_acadmic_year.start_date.year}-{existing_acadmic_year.end_date.year}"
            existing_acadmic_year.name = academic_name
            existing_acadmic_year.updated_by = current_user.id
            existing_acadmic_year.updated_at = datetime.now()
            existing_acadmic_year.status = acadmic_year_req.status
            db.add(existing_acadmic_year)
            db.commit()
            db.refresh(existing_acadmic_year)
            return {"message": "Academic year updated successfully", "data": existing_acadmic_year}
        created_by = current_user.id
        start_date = acadmic_year_req.start_date
        end_date = acadmic_year_req.end_date
        start_year = start_date.year
        end_year = end_date.year
        academic_name = f"{start_year}-{end_year}"
        already_exists = db.query(AcademicYear.id).filter(AcademicYear.name == academic_name, AcademicYear.status == 1, AcademicYear.institute_id == current_user.institute_id, AcademicYear.id != acadmic_year_req.id).first()
        if already_exists:
            return JSONResponse(
                status_code=400,
                content={"message": "Academic year already exists"}
            )
        


        acadmic_year = AcademicYear(
            name=academic_name,
            start_date=start_date,
            end_date=end_date,
            status=acadmic_year_req.status,
            institute_id=current_user.institute_id,
            created_by=created_by,
            updated_by=created_by
        )

        db.add(acadmic_year)
        db.flush()
        db.refresh(acadmic_year)
        first_ac_year = db.query(AcademicYear).filter(AcademicYear.institute_id == current_user.institute_id, AcademicYear.status == 1).all()
        if len(first_ac_year) == 0:
            current_user.academic_year = acadmic_year.id
            db.add(current_user)
        db.commit()
        db.refresh(acadmic_year)
        return {"message": "Academic year created successfully", "data": acadmic_year}
    except Exception as e:
        print(traceback.print_exc())
        raise HTTPException(status_code=500, detail="Internal Server Error")

@router.get("/get_acadmic_year")
@authenticate_request
async def get_academic_year(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        acadmic_year = db.query(AcademicYear).filter(
            AcademicYear.institute_id == current_user.institute_id,
            AcademicYear.status.in_([1, 2, 3])
        ).all()
        if not acadmic_year:
            return JSONResponse(
                status_code=404,
                content={"message": "Academic year not found"}
            )
        all_data = []
        all_created_by = {user.id: user.first_name for user in db.query(Users.id, Users.first_name).filter(Users.id.in_([ay.created_by for ay in acadmic_year])).all()}
        all_updated_by = {user.id: user.first_name for user in db.query(Users.id, Users.first_name).filter(Users.id.in_([ay.updated_by for ay in acadmic_year])).all()}
        for data in acadmic_year:
            duration = (data.end_date - data.start_date).days
            academic_year_data = {
                "id": data.id,
                "name": data.name,
                "start_date": data.start_date,
                "end_date": data.end_date,
                "duration_in_days": duration,
                "status": data.status,
                "institute_id": data.institute_id,
                "created_at": data.created_at,
                "updated_at": data.updated_at,
                "created_by": data.created_by,
                "updated_by": data.updated_by,
                "created_by_name": all_created_by.get(data.created_by, "") if data.created_by else "",
                "updated_by_name": all_updated_by.get(data.updated_by, "") if data.updated_by else ""
            }
            all_data.append(academic_year_data)
        
        current_acadmic_year = db.query(Users.academic_year).filter(Users.id == current_user.id).first()

        return {"message": "Academic year fetched successfully", "data": all_data, "current_academic_year": current_acadmic_year.academic_year}
    except Exception as e:
        print(traceback.print_exc())
        raise HTTPException(status_code=500, detail="Internal Server Error")
    
@router.post("/set_current_academic_year")
@authenticate_request
def set_current_academic_year(request: Request, changeAcademicYear: ChangeAcademicYearRequest, db: Session = Depends(get_db), current_user=None):
    try:

        is_admin = current_user.role == 2

        if not is_admin:
            return JSONResponse(
                status_code=403,
                content={"message": "Permission denied"}
            )

        academic_year = db.query(AcademicYear).filter(AcademicYear.id == changeAcademicYear.id, AcademicYear.status == 1, AcademicYear.institute_id == current_user.institute_id).first()
        if not academic_year:
            return JSONResponse(
                status_code=404,
                content={"message": "Academic year not found"}
            )

        # Set the current academic year
        current_academic_year = db.query(Users).filter(Users.id == current_user.id, Users.institute_id == current_user.institute_id).first()
        if current_academic_year:
            current_academic_year.academic_year = academic_year.id
        else:
            return JSONResponse(
                status_code=400,
                content={"message": "Unable to set current academic year"}
            )
        
        db.commit()
        db.refresh(current_academic_year)
        return JSONResponse(
            status_code=200,
            content={"message": "Current academic year set successfully"}
        )
    except Exception as e:
        print(traceback.print_exc())
        raise HTTPException(status_code=500, detail="Internal Server Error")