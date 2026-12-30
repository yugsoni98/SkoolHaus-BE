"""/api/v1/me/home: one call for the app's first screen. A guardian gets their children,
a pupil their own day, a teacher their classes; an account that is more than one gets each
part that applies."""

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.modules.access.actor import CurrentActor, self_only
from app.modules.attendance.sheet import today as ist_today
from app.modules.home import build
from app.modules.identity.models import Person
from app.modules.people.models import Student
from app.modules.people.visibility import own_student_ids

router = APIRouter()


@router.get("/home", dependencies=[self_only()])
async def home(request: Request, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    registry = request.app.state.registry
    today = ist_today()
    students = [
        (s, p)
        for s, p in (
            await db.execute(
                select(Student, Person)
                .join(Person, Person.id == Student.person_id)
                .where(Student.id.in_(own_student_ids(actor)), Student.status == "enrolled")
                .order_by(Person.birth_date, Person.first_name, Student.id)
            )
        ).all()
    ]
    out: dict[str, Any] = {"date": today.isoformat()}
    if students:
        out["family"] = await build.family_home(
            db, registry, actor.org_id, actor.account_id, students, today
        )
    day = await build.teacher_day(db, registry, actor.org_id, actor.account_id, today)
    if day["classes"]:
        out["teaching"] = day
    if "family" not in out and "teaching" not in out:
        out["unread_notices"] = await build.unread_notices(db, actor.account_id)
    return out


@router.get("/dashboard", dependencies=[self_only()])
async def dashboard(request: Request, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """The staff dashboard for the school in X-School-Id: real figures only."""
    from app.core.http.errors import ValidationFailed
    from app.modules.home.dashboard import summary

    if actor.current_school_id is None:
        raise ValidationFailed("Choose a school first", code="school.required")
    return await summary(
        db, request.app.state.registry, actor, actor.current_school_id, ist_today()
    )
