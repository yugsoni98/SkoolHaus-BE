"""Scope checks shared by the academic routes."""

import uuid

from app.core.http.errors import NotFound
from app.modules.access.actor import Actor


def check_school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    """Reading needs any part of the school (a teacher's own sections count); changing needs
    the whole school. Records outside look the same as missing ones."""
    scope = actor.scope_for(code)
    ok = (
        scope.touches_school(school_id)
        if code.endswith(".read")
        else scope.covers_school(school_id)
    )
    if not ok:
        raise NotFound(code="record.not_found")
