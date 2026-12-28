"""ClassHive API entry point. Filled in over B0 steps 2-7."""

from fastapi import FastAPI


def create_app() -> FastAPI:
    return FastAPI(title="ClassHive API", version="0.1.0")


app = create_app()
