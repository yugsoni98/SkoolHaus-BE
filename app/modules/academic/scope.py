"""Scope checks shared by the academic routes."""

import uuid

from app.core.http.errors import NotFound
from app.modules.access.actor import Actor


def check_school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    """Records outside the caller's schools look the same as missing ones."""
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")
