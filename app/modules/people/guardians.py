"""Guardians and their links to students (filled in by B3.3)."""

import uuid
from typing import Any

from sqlalchemy import select

from app.modules.people.models import Student


def child_ids_stmt(account_id: uuid.UUID) -> Any:
    return select(Student.id).where(Student.id.is_(None))
