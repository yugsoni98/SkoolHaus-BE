from fastapi import FastAPI
from auth.api import router as auth_router
from institute.api import institute_router
from users.api import router as users_router
from academic_year.api import router as academic_year_router
from course.api import course_router
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

app = FastAPI()

app.add_middleware(GZipMiddleware, minimum_size=1000)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],      
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router, prefix="/auth", tags=["Authentication"])
app.include_router(institute_router, prefix="/institute", tags=["Institute"])
app.include_router(academic_year_router, prefix="/academic_year", tags=["Academic Year"])
app.include_router(course_router, prefix="/course", tags=["Course"])

# app.include_router(users_router, prefix="/users", tags=["Users"])
