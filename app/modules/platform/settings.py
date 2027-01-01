from pydantic import BaseModel, Field


class PlatformSettings(BaseModel):
    """Read school value, then organisation value, then these defaults."""

    # Files made in the background (exports, report card bundles) are cleared away this
    # many days after they were made; the person makes the file again if they need it.
    job_file_days: int = Field(7, ge=1, le=90)
