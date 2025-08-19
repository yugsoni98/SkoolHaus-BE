from fastapi import FastAPI
from auth.api import router as auth_router
from institute.api import institute_router
from users.api import router as users_router

app = FastAPI()

app.include_router(auth_router, prefix="/auth", tags=["Authentication"])
app.include_router(institute_router, prefix="/institute", tags=["Institute"])
# app.include_router(users_router, prefix="/users", tags=["Users"])
