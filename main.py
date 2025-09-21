from fastapi import FastAPI
from auth.api import router as auth_router
from institute.api import institute_router
from subject.api import subject_router
from users.api import router as users_router
from academic_year.api import router as academic_year_router
from course.api import course_router
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.openapi.utils import get_openapi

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
app.include_router(subject_router, prefix="/subject", tags=["Subject"])
# app.include_router(users_router, prefix="/users", tags=["Users"])

# 🔑 Custom OpenAPI to add Bearer token support
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title="ClassHive API",
        version="1.0.0",
        description="API documentation for ClassHive",
        routes=app.routes,
    )
    openapi_schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT"
        }
    }
    # Apply BearerAuth globally (to all endpoints)
    for path in openapi_schema["paths"].values():
        for method in path.values():
            method.setdefault("security", []).append({"BearerAuth": []})
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi
