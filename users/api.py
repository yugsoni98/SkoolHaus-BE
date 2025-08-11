from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from auth.models import LoginInfo
from users.models import Users
from core.utils import verify_password, hash_password
from users.db import get_db
from users.schemas import UserSchema

router = APIRouter()

#THIS IS AN DUMMY TESTING API FOR ADDING USER
@router.post("/adduser", response_model=UserSchema)
def add_user(user: UserSchema, db: Session = Depends(get_db)):
    try:
        
        password = user.password
        hashed_password = hash_password(password)
        user.password = hashed_password
        new_user = Users(**user.dict())
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        return UserSchema.model_validate(new_user)
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"detail": str(e)})