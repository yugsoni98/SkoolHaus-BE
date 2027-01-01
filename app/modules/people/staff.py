"""Staff profiles, safety checks (CBSE asks for police verification and a psychometric check
for every staff member) and staff leaving."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import TeachingAssignment
from app.modules.access import permissions
from app.modules.access.models import Role, RoleAssignment
from app.modules.audit.writer import audit
from app.modules.identity.models import LoginIdentity, UserAccount
from app.modules.identity.sessions import revoke_all_for_account
from app.modules.people.models import (
    Guardian,
    StaffCheck,
    StaffProfile,
    StudentGuardian,
)
from app.modules.people.schemas import CheckIn, StaffIn, StaffPatch
from app.modules.people.settings import PeopleSettings
from app.modules.platform.models import School

REQUIRED_CHECKS = ("police_verification", "psychometric")


async def create(
    db: AsyncSession, body: StaffIn, settings: PeopleSettings, actor_id: uuid.UUID | None
) -> StaffProfile:
    account = await db.get(UserAccount, body.account_id)
    if account is None or account.kind != "staff":
        raise ValidationFailed("Staff profiles are for staff accounts", code="people.not_staff")
    school = await db.get(School, body.main_school_id)
    if school is None:
        raise NotFound(code="platform.school_not_found")
    code = body.employee_code
    if not code:
        seq = await next_number(db, school.org_id, school.id, "employee")
        code = format_number(
            settings.employee_code_pattern, short=school.code, year=body.joined_on.year, seq=seq
        )
    row = StaffProfile(
        id=uuid7(),
        org_id=school.org_id,
        account_id=account.id,
        employee_code=code,
        designation=body.designation,
        department=body.department,
        main_school_id=school.id,
        joined_on=body.joined_on,
        employment_type=body.employment_type,
        qualifications=[q.model_dump() for q in body.qualifications],
        can_teach=body.can_teach,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "This account already has a profile, or the code is taken", code="people.staff_exists"
        ) from exc
    await audit(
        db,
        "people.staff.created",
        target_type="staff",
        target_id=row.id,
        changes={"employee_code": code, "school_id": str(school.id)},
    )
    return row


async def change(
    db: AsyncSession, row: StaffProfile, body: StaffPatch, actor_id: uuid.UUID | None
) -> StaffProfile:
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        if v is not None:
            setattr(row, k, v)
    row.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "people.staff.updated",
        target_type="staff",
        target_id=row.id,
        changes={"fields": sorted(data)},
    )
    return row


async def get(db: AsyncSession, staff_id: uuid.UUID) -> StaffProfile:
    row = await db.get(StaffProfile, staff_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def add_check(
    db: AsyncSession, row: StaffProfile, body: CheckIn, actor_id: uuid.UUID | None
) -> StaffCheck:
    if body.valid_until and body.valid_until < body.done_on:
        raise ValidationFailed(
            "The check can't expire before it was done", code="people.check_dates"
        )
    check = StaffCheck(
        id=uuid7(),
        org_id=row.org_id,
        staff_id=row.id,
        kind=body.kind,
        done_on=body.done_on,
        valid_until=body.valid_until,
        result=body.result,
        reference=body.reference,
        note=body.note,
        created_by=actor_id,
    )
    db.add(check)
    await db.flush()
    await audit(
        db,
        "people.staff.check_recorded",
        target_type="staff",
        target_id=row.id,
        changes={"kind": body.kind, "result": body.result},
        sensitive=frozenset({"staff_check"}),
    )
    return check


async def checks(db: AsyncSession, staff_id: uuid.UUID) -> list[StaffCheck]:
    rows = await db.execute(
        select(StaffCheck)
        .where(StaffCheck.staff_id == staff_id)
        .order_by(StaffCheck.done_on.desc())
    )
    return list(rows.scalars())


def check_state(rows: Sequence[StaffCheck], kind: str, today: date) -> str:
    latest = next((c for c in rows if c.kind == kind), None)
    if latest is None:
        return "missing"
    if latest.valid_until and latest.valid_until < today:
        return "expired"
    return latest.result  # clear, concern, pending


async def safety_list(db: AsyncSession, school_ids: set[uuid.UUID] | None) -> list[dict[str, Any]]:
    stmt = select(StaffProfile).where(StaffProfile.status != "left")
    if school_ids is not None:
        stmt = stmt.where(StaffProfile.main_school_id.in_(school_ids))
    today = school_today()
    out = []
    for row in (await db.execute(stmt.order_by(StaffProfile.employee_code))).scalars():
        cs = await checks(db, row.id)
        states = {k: check_state(cs, k, today) for k in REQUIRED_CHECKS}
        if any(s != "clear" for s in states.values()):
            out.append(
                {
                    "staff_id": str(row.id),
                    "employee_code": row.employee_code,
                    "designation": row.designation,
                    "checks": states,
                }
            )
    return out


async def leave(
    db: AsyncSession, row: StaffProfile, on: date, reason: str, actor_id: uuid.UUID | None
) -> StaffProfile:
    if on < row.joined_on:
        raise ValidationFailed("They can't leave before they joined", code="people.leave_dates")
    row.left_on, row.leaving_reason = on, reason
    row.status = "left" if on <= school_today() else "leaving"
    ended = await db.execute(
        select(TeachingAssignment).where(
            TeachingAssignment.account_id == row.account_id,
            or_(TeachingAssignment.valid_until.is_(None), TeachingAssignment.valid_until > on),
        )
    )
    count = 0
    for a in ended.scalars():
        if a.valid_from > on:
            await db.delete(a)
        else:
            a.valid_until = on
        count += 1
    await db.flush()
    if row.status == "left":
        await _end_access(db, row)
    else:
        await permissions.invalidate(db, row.org_id, [row.account_id])
    await audit(
        db,
        "people.staff.leaving",
        target_type="staff",
        target_id=row.id,
        changes={"on": str(on), "reason": reason, "assignments_ended": count},
    )
    return row


async def _guardian_role(db: AsyncSession, account_id: uuid.UUID) -> uuid.UUID | None:
    """The account's parent role, when it is also a parent or guardian of pupils here."""
    linked = (
        await db.execute(
            select(Guardian.id)
            .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
            .where(Guardian.account_id == account_id)
            .limit(1)
        )
    ).first()
    if linked is None:
        return None
    return (
        await db.execute(
            select(RoleAssignment.id)
            .join(Role, Role.id == RoleAssignment.role_id)
            .where(
                RoleAssignment.account_id == account_id,
                Role.template_key == "guardian",
                or_(RoleAssignment.valid_until.is_(None), RoleAssignment.valid_until > func.now()),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def _phone_sign_in(db: AsyncSession, account: UserAccount) -> None:
    """Parents sign in with a code sent to their phone. A leaver who signed in by email only
    gets their guardian record's phone as a sign-in too."""
    has_phone = (
        await db.execute(
            select(LoginIdentity.id).where(
                LoginIdentity.account_id == account.id, LoginIdentity.kind == "phone"
            )
        )
    ).first()
    if has_phone is not None:
        return
    phones = (
        await db.execute(select(Guardian.phones).where(Guardian.account_id == account.id))
    ).scalar_one_or_none()
    if phones:
        db.add(
            LoginIdentity(
                id=uuid7(),
                org_id=account.org_id,
                account_id=account.id,
                kind="phone",
                identifier=phones[0],
                verified=True,
            )
        )


async def _end_access(db: AsyncSession, row: StaffProfile) -> None:
    """Staff access ends. A leaver who is also a parent here keeps the parent role only: every
    other role ends now, and the account signs in as a parent from then on (by phone code)."""
    account = await db.get(UserAccount, row.account_id)
    keep = await _guardian_role(db, row.account_id) if account is not None else None
    if account is not None and keep is not None:
        ended = (
            await db.execute(
                select(RoleAssignment).where(
                    RoleAssignment.account_id == account.id,
                    RoleAssignment.id != keep,
                    or_(
                        RoleAssignment.valid_until.is_(None),
                        RoleAssignment.valid_until > func.now(),
                    ),
                )
            )
        ).scalars()
        now = datetime.now(UTC)
        count = 0
        for a in ended:
            a.valid_until = max(now, a.valid_from)
            count += 1
        was_kind = account.kind
        account.kind = "guardian"
        await _phone_sign_in(db, account)
        await db.flush()
        await revoke_all_for_account(db, account.id, "staff_left")
        await audit(
            db,
            "people.staff.parent_access_kept",
            target_type="staff",
            target_id=row.id,
            changes={"roles_ended": count, "kind": [was_kind, "guardian"]},
        )
    elif account is not None and account.status != "disabled":
        account.status = "disabled"
        await db.flush()
        await revoke_all_for_account(db, account.id, "staff_left")
    await permissions.invalidate(db, row.org_id, [row.account_id])


async def end_leavers(sessions: async_sessionmaker[AsyncSession]) -> int:
    """Daily: staff whose leaving date has come lose access."""
    count = 0
    async with sessions() as db, db.begin():
        orgs = (await db.execute(text("SELECT org_id FROM tenant_route"))).scalars().all()
        for org_id in orgs:
            await db.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)})
            rows = (
                (
                    await db.execute(
                        select(StaffProfile).where(
                            StaffProfile.status == "leaving", StaffProfile.left_on <= school_today()
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.status = "left"
                await _end_access(db, row)
                count += 1
        await db.execute(text("SELECT set_config('app.org_id', '', true)"))
    return count


def staff_out(row: StaffProfile, name: str | None = None) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "name": name,
        "employee_code": row.employee_code,
        "designation": row.designation,
        "department": row.department,
        "main_school_id": str(row.main_school_id),
        "joined_on": row.joined_on.isoformat(),
        "employment_type": row.employment_type,
        "qualifications": row.qualifications,
        "can_teach": row.can_teach,
        "status": row.status,
        "left_on": row.left_on.isoformat() if row.left_on else None,
    }


def check_out(c: StaffCheck) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "kind": c.kind,
        "done_on": c.done_on.isoformat(),
        "valid_until": c.valid_until.isoformat() if c.valid_until else None,
        "result": c.result,
        "reference": c.reference,
        "note": c.note,
    }
