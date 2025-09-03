import traceback
from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from core.utils import verify_password
from core.decorators import authenticate_request
from course.db import get_db



