from fastapi import FastAPI
from institute.apis import router as institute_router

app = FastAPI()

app.include_router(institute_router, prefix="/institute", tags=["Institute"])
