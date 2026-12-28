"""
Users API — User management endpoints.

All endpoints are async.
"""

import traceback
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.decorators import authenticate_request
from core.utils import hash_password
from users.models import Users
from users.schemas import UserSchema

router = APIRouter()


@router.post("/adduser", response_model=UserSchema)
@authenticate_request
async def add_user(request: Request, user: UserSchema, db: Session = Depends(get_db), current_user=None):
    """
    Add a new user (admin-only utility endpoint).
    Password is hashed before storage.
    """
    try:
        user_data = user.model_dump()
        user_data["password"] = hash_password(user_data["password"])
        new_user = Users(**user_data)
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        return UserSchema.model_validate(new_user)
    except Exception as e:
        db.rollback()
        print(traceback.format_exc())
        return JSONResponse(status_code=500, content={"detail": str(e)})