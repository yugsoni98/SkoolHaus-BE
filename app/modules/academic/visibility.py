"""What part of a year's structure a caller may see. School-wide readers see everything in
their schools; section-scoped readers (B2.7) see only their own sections."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.academic.models import AcademicYear
from app.modules.access.actor import Actor


async def filter_classes(
    db: AsyncSession, actor: Actor, code: str, year: AcademicYear, classes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    scope = actor.scope_for(code)
    if scope.org or year.school_id in scope.schools:
        return classes
    sections = scope.sections
    out = []
    for c in classes:
        mine = [s for s in c["sections"] if s["id"] in {str(x) for x in sections}]
        if mine:
            out.append({**c, "sections": mine})
    return out
