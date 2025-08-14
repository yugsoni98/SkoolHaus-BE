from fastapi import FastAPI
from institute.apis import institute_router

app = FastAPI(root_path="/institute")

app.include_router(institute_router, prefix="/institute", tags=["Institute"])
