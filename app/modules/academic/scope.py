"""Scope checks shared by the academic routes."""

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound
from app.modules.access.actor import Actor

OwnSchools = Callable[[AsyncSession, uuid.UUID], Awaitable[set[uuid.UUID]]]
_own_schools: OwnSchools | None = None


def set_own_schools_resolver(resolver: OwnSchools) -> None:
    """The people module says which schools an account's own records sit in (a student's
    school, a guardian's children's schools)."""
    global _own_schools
    _own_schools = resolver


async def own_schools(db: AsyncSession, account_id: uuid.UUID) -> set[uuid.UUID]:
    return await _own_schools(db, account_id) if _own_schools else set()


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
