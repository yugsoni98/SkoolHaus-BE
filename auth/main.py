from fastapi import FastAPI
from auth.api import router as auth_router

app = FastAPI(root_path="/auth")

app.include_router(auth_router, prefix="/auth", tags=["Authentication"])
