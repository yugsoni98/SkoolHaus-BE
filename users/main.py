from fastapi import FastAPI
from users.api import router as users_router

app = FastAPI(root_path="/users")

app.include_router(users_router, prefix="/users", tags=["Users"])
