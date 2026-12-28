import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict


class SchoolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: dict[str, str]
    code: str
    udise_code: str | None
    board_affiliations: list[Any]
    status: str
