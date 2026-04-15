"""
Academic Year API — Manage academic sessions per institute.

All endpoints are async.
"""

import traceback
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from academic_year.models import AcademicYear
from academic_year.schemas import AddAcademicYearRequest, ChangeAcademicYearRequest
from core.database import get_db
from core.decorators import authenticate_request
from users.models import Users

router = APIRouter()


@router.post("/add_academic_year")
@authenticate_request
async def add_academic_year(
    request: Request,
    acadmic_year_req: AddAcademicYearRequest,
    db: Session = Depends(get_db),
    current_user=None,
):
    """
    Create or update an academic year.
    - If `id` is provided → update/soft-delete.
    - Otherwise → create new.
    Academic year name is auto-generated as "{start_year}-{end_year}".
    """
    try:
        if acadmic_year_req.id:
            existing = db.query(AcademicYear).filter(AcademicYear.id == acadmic_year_req.id).first()
            if not existing:
                return JSONResponse(status_code=404, content={"message": "Academic year not found"})

            # Soft-delete
            if acadmic_year_req.status == 0:
                if acadmic_year_req.id == current_user.academic_year:
                    return JSONResponse(status_code=400, content={"message": "Cannot delete the current academic year"})
                existing.status = 0
                db.add(existing)
                db.commit()
                return {"message": "Academic year deleted successfully", "data": {"id": existing.id}}

            if existing.start_date > acadmic_year_req.end_date:
                return JSONResponse(status_code=400, content={"message": "Start date cannot be after end date"})

            existing.end_date = acadmic_year_req.end_date
            existing.name = f"{existing.start_date.year}-{acadmic_year_req.end_date.year}"
            existing.updated_by = current_user.id
            existing.updated_at = datetime.now()
            existing.status = acadmic_year_req.status
            db.add(existing)
            db.commit()
            db.refresh(existing)
            return {"message": "Academic year updated successfully", "data": {"id": existing.id, "name": existing.name}}

        # Create
        start_date, end_date = acadmic_year_req.start_date, acadmic_year_req.end_date
        name = f"{start_date.year}-{end_date.year}"

        already_exists = (
            db.query(AcademicYear.id)
            .filter(
                AcademicYear.name == name,
                AcademicYear.status == 1,
                AcademicYear.institute_id == current_user.institute_id,
            )
            .first()
        )
        if already_exists:
            return JSONResponse(status_code=400, content={"message": "Academic year already exists"})

        new_ay = AcademicYear(
            name=name,
            start_date=start_date,
            end_date=end_date,
            status=acadmic_year_req.status,
            institute_id=current_user.institute_id,
            created_by=current_user.id,
            updated_by=current_user.id,
        )
        db.add(new_ay)
        db.flush()
        db.refresh(new_ay)

        # If first academic year for this institute, auto-set it as the user's active year
        existing_count = (
            db.query(AcademicYear)
            .filter(AcademicYear.institute_id == current_user.institute_id, AcademicYear.status == 1)
            .count()
        )
        if existing_count == 1:
            current_user.academic_year = new_ay.id
            db.add(current_user)

        db.commit()
        db.refresh(new_ay)
        return {"message": "Academic year created successfully", "data": {"id": new_ay.id, "name": new_ay.name}}

    except Exception as e:
        print(traceback.print_exc())
        raise HTTPException(status_code=500, detail="Internal Server Error")


@router.get("/get_acadmic_year")
@authenticate_request
async def get_academic_year(request: Request, db: Session = Depends(get_db), current_user=None):
    """List all academic years for the current institute with duration and creator info."""
    try:
        years = (
            db.query(AcademicYear)
            .filter(
                AcademicYear.institute_id == current_user.institute_id,
                AcademicYear.status.in_([1, 2, 3]),
            )
            .all()
        )
        if not years:
            return JSONResponse(status_code=404, content={"message": "Academic year not found"})

        all_user_ids = {y.created_by for y in years} | {y.updated_by for y in years}
        user_name_map = {
            u.id: u.first_name or ""
            for u in db.query(Users.id, Users.first_name).filter(Users.id.in_(all_user_ids)).all()
        }

        data = [
            {
                "id": y.id,
                "name": y.name,
                "start_date": str(y.start_date),
                "end_date": str(y.end_date),
                "duration_in_days": (y.end_date - y.start_date).days,
                "status": y.status,
                "institute_id": y.institute_id,
                "created_at": str(y.created_at),
                "updated_at": str(y.updated_at),
                "created_by": y.created_by,
                "updated_by": y.updated_by,
                "created_by_name": user_name_map.get(y.created_by, ""),
                "updated_by_name": user_name_map.get(y.updated_by, ""),
            }
            for y in years
        ]

        current_ay = db.query(Users.academic_year).filter(Users.id == current_user.id).scalar()
        return {"message": "Academic year fetched successfully", "data": data, "current_academic_year": current_ay}

    except Exception as e:
        print(traceback.print_exc())
        raise HTTPException(status_code=500, detail="Internal Server Error")


@router.post("/set_current_academic_year")
@authenticate_request
async def set_current_academic_year(
    request: Request,
    changeAcademicYear: ChangeAcademicYearRequest,
    db: Session = Depends(get_db),
    current_user=None,
):
    """Set the active academic year for the admin user (only Admins allowed)."""
    try:
        if current_user.role != 2:
            return JSONResponse(status_code=403, content={"message": "Permission denied"})

        academic_year = (
            db.query(AcademicYear)
            .filter(
                AcademicYear.id == changeAcademicYear.id,
                AcademicYear.status == 1,
                AcademicYear.institute_id == current_user.institute_id,
            )
            .first()
        )
        if not academic_year:
            return JSONResponse(status_code=404, content={"message": "Academic year not found"})

        user = db.query(Users).filter(Users.id == current_user.id).first()
        if not user:
            return JSONResponse(status_code=400, content={"message": "Unable to set current academic year"})

        user.academic_year = academic_year.id
        db.commit()
        return JSONResponse(status_code=200, content={"message": "Current academic year set successfully"})

    except Exception as e:
        print(traceback.print_exc())
        raise HTTPException(status_code=500, detail="Internal Server Error")