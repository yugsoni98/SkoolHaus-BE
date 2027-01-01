"""Guardians and their links to students. A guardian account reaches only linked children."""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.access import permissions
from app.modules.access.models import Role, RoleAssignment
from app.modules.access.permissions import Effective
from app.modules.access.service import Grantor, assign
from app.modules.audit.writer import SENSITIVE_FIELDS, audit, diff
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.invites import send_invite
from app.modules.identity.models import LoginIdentity, Person, UserAccount
from app.modules.identity.normalise import normalise_email, normalise_phone
from app.modules.people.models import (
    ConsentRecord,
    Guardian,
    GuardianMatchFlag,
    GuardianPhone,
    PersonDocument,
    Student,
    StudentGuardian,
)
from app.modules.people.schemas import GuardianIn, GuardianPatch, LinkIn, LinkPatch


def child_ids_stmt(account_id: uuid.UUID) -> Any:
    """The children a guardian account reaches in the portal. A link with a restriction on
    it (a court order, say) gives no portal access at all; staff still see the restriction."""
    return (
        select(StudentGuardian.student_id)
        .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
        .where(Guardian.account_id == account_id, StudentGuardian.restriction.is_(None))
    )


async def child_schools(db: AsyncSession, account_id: uuid.UUID) -> set[uuid.UUID]:
    rows = await db.execute(
        select(Student.school_id).where(
            Student.id.in_(child_ids_stmt(account_id))
            | Student.person_id.in_(
                select(UserAccount.person_id).where(UserAccount.id == account_id)
            )
        )
    )
    return set(rows.scalars())


def _register() -> None:
    from app.modules.academic.scope import set_own_schools_resolver

    set_own_schools_resolver(child_schools)


_register()


def _phones(raw: list[str]) -> list[str]:
    return list(dict.fromkeys(normalise_phone(p) for p in raw))


async def create(
    db: AsyncSession, org_id: uuid.UUID, body: GuardianIn, actor_id: uuid.UUID | None
) -> Guardian:
    person = Person(
        id=uuid7(),
        org_id=org_id,
        first_name=body.first_name.strip(),
        last_name=body.last_name,
        preferred_language=body.preferred_language,
        created_by=actor_id,
    )
    db.add(person)
    row = Guardian(
        id=uuid7(),
        org_id=org_id,
        person_id=person.id,
        phones=_phones(body.phones),
        email=normalise_email(body.email) if body.email else None,
        occupation=body.occupation,
        education_level=body.education_level,
        income_band=body.income_band,
        address=body.address or {},
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(db, "people.guardian.created", target_type="guardian", target_id=row.id)
    return row


async def change(
    db: AsyncSession, row: Guardian, body: GuardianPatch, actor_id: uuid.UUID | None
) -> Guardian:
    person = await db.get(Person, row.person_id)
    assert person is not None
    fields = ("occupation", "education_level", "income_band", "address")
    before = {
        "first_name": person.first_name,
        "last_name": person.last_name,
        "phones": list(row.phones or []),
        "email": row.email,
        **{f: getattr(row, f) for f in fields},
    }
    for f in ("first_name", "last_name"):
        v = getattr(body, f)
        if v is not None:
            setattr(person, f, v)
    if body.phones is not None:
        row.phones = _phones(body.phones)
    if body.email is not None:
        row.email = normalise_email(body.email) if body.email else None
    for f in fields:
        v = getattr(body, f)
        if v is not None:
            setattr(row, f, v)
    row.updated_by = actor_id
    await db.flush()
    after = {
        "first_name": person.first_name,
        "last_name": person.last_name,
        "phones": list(row.phones or []),
        "email": row.email,
        **{f: getattr(row, f) for f in fields},
    }
    # Names and occupation keep old and new values; phones, email, income and address keep
    # only that they changed, with keyed fingerprints.
    changes = diff(before, after)
    await audit(
        db,
        "people.guardian.updated",
        target_type="guardian",
        target_id=row.id,
        changes={"fields": sorted(changes), **changes},
    )
    return row


async def find_by_phone(db: AsyncSession, phone: str) -> list[Guardian]:
    number = normalise_phone(phone)
    rows = await db.execute(
        select(Guardian)
        .join(GuardianPhone, GuardianPhone.guardian_id == Guardian.id)
        .where(GuardianPhone.phone == number)
        .distinct()
    )
    return list(rows.scalars())


_TITLES = {"mr", "mrs", "ms", "miss", "shri", "sri", "smt", "shrimati", "kumari", "km", "dr"}


def name_key(first: str | None, last: str | None = None) -> str:
    """One spelling of a name to compare: lower case, no dots or titles, single spaces."""
    text_ = re.sub(r"[^\w\s]", " ", f"{first or ''} {last or ''}".lower())
    return " ".join(w for w in text_.split() if w not in _TITLES)


async def _relations(db: AsyncSession, guardian_id: uuid.UUID) -> set[str]:
    rows = await db.execute(
        select(StudentGuardian.relation).where(StudentGuardian.guardian_id == guardian_id)
    )
    return set(rows.scalars())


async def attach(
    db: AsyncSession,
    student: Student,
    body: GuardianIn,
    relation: str,
    is_primary: bool,
    source: str,
    actor_id: uuid.UUID | None,
) -> tuple[Guardian, int]:
    """Link a guardian from an import row or an application to a child. A guardian on record
    is reused only when the phone, the name and the relation all match. The same phone with
    another name (a father and mother sharing a number, or a mistyped one) makes a new
    guardian; where that other person isn't already this child's, staff get a "possible same
    family" flag. Never links one guardian to the same child twice. Returns the guardian and
    how many flags were raised."""
    key = name_key(body.first_name, body.last_name)
    phones = _phones(body.phones)
    mine = (
        await db.execute(
            select(Guardian, Person, StudentGuardian.relation)
            .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id == student.id)
        )
    ).all()
    for g, p, rel in mine:
        if name_key(p.first_name, p.last_name) != key:
            continue
        if (phones and set(phones) & set(g.phones)) or (not phones and rel == relation):
            return g, 0  # already this child's guardian
    linked = {g.id for g, _, _ in mine}
    others: list[tuple[Guardian, str]] = []
    for number in phones[:1]:
        for g in await find_by_phone(db, number):
            if g.id in linked:
                continue  # the child's other parent on the same phone
            who = await db.get(Person, g.person_id)
            assert who is not None
            rels = await _relations(db, g.id)
            if name_key(who.first_name, who.last_name) != key:
                others.append((g, "other_name"))
            elif rels and relation not in rels:
                others.append((g, "other_relation"))
            else:  # a sibling's guardian already on record
                await link(
                    db, student, g, LinkIn(relation=relation, is_primary=is_primary), actor_id
                )
                return g, 0
    guardian = await create(db, student.org_id, body, actor_id)
    await link(db, student, guardian, LinkIn(relation=relation, is_primary=is_primary), actor_id)
    for other, why in others:
        flag = GuardianMatchFlag(
            id=uuid7(),
            org_id=student.org_id,
            school_id=student.school_id,
            student_id=student.id,
            guardian_id=guardian.id,
            other_guardian_id=other.id,
            reason=why,
            source=source,
            created_by=actor_id,
        )
        db.add(flag)
        await db.flush()
        await audit(
            db,
            "people.guardian.flagged",
            target_type="student",
            target_id=student.id,
            changes={
                "guardian_id": str(guardian.id),
                "other_guardian_id": str(other.id),
                "reason": why,
                "source": source,
            },
        )
    return guardian, len(others)


async def resolve_flag(
    db: AsyncSession, flag: GuardianMatchFlag, action: str, actor_id: uuid.UUID | None
) -> GuardianMatchFlag:
    """separate: they are different people, keep both. merge: the new guardian was the one on
    record all along; its children, documents and consents move over and it is removed."""
    if flag.status != "open":
        raise Conflict("This has already been settled", code="people.flag_closed")
    now = datetime.now(UTC)
    if action == "merge":
        new = await db.get(Guardian, flag.guardian_id)
        keep = await db.get(Guardian, flag.other_guardian_id)
        assert new is not None
        assert keep is not None
        if new.account_id:
            raise Conflict(
                "This guardian already signs in; merge them by hand",
                code="people.merge_account",
            )
        moved = []
        for row in (
            await db.execute(select(StudentGuardian).where(StudentGuardian.guardian_id == new.id))
        ).scalars():
            has = (
                await db.execute(
                    select(StudentGuardian.id).where(
                        StudentGuardian.student_id == row.student_id,
                        StudentGuardian.guardian_id == keep.id,
                    )
                )
            ).first()
            if has is None:
                row.guardian_id = keep.id
                moved.append(str(row.student_id))
            else:
                await db.delete(row)
        await db.execute(
            update(ConsentRecord)
            .where(ConsentRecord.guardian_id == new.id)
            .values(guardian_id=keep.id)
        )
        await db.execute(
            update(PersonDocument)
            .where(PersonDocument.subject_type == "guardian", PersonDocument.subject_id == new.id)
            .values(subject_id=keep.id)
        )
        keep.phones = list(dict.fromkeys([*keep.phones, *new.phones]))[:3]
        keep.email = keep.email or new.email
        keep.occupation = keep.occupation or new.occupation
        # Flags that named the merged guardian now name the one kept; any that end up
        # naming one guardian twice are settled by this merge.
        for col in (GuardianMatchFlag.guardian_id, GuardianMatchFlag.other_guardian_id):
            await db.execute(
                update(GuardianMatchFlag).where(col == new.id).values({col.key: keep.id})
            )
        await db.execute(
            update(GuardianMatchFlag)
            .where(
                GuardianMatchFlag.status == "open",
                GuardianMatchFlag.guardian_id == GuardianMatchFlag.other_guardian_id,
            )
            .values(status="merged", resolved_by=actor_id, resolved_at=now)
        )
        await db.refresh(flag)
        await db.flush()
        await db.execute(delete(Guardian).where(Guardian.id == new.id))
        await db.flush()
        if keep.account_id:
            await permissions.invalidate(db, keep.org_id, [keep.account_id])
        await audit(
            db,
            "people.guardian.merged",
            target_type="guardian",
            target_id=keep.id,
            changes={"merged": str(new.id), "students": moved, "flag_id": str(flag.id)},
        )
    else:
        flag.status, flag.resolved_by, flag.resolved_at = "separate", actor_id, now
        await db.flush()
    await audit(
        db,
        "people.guardian_flag.resolved",
        target_type="student",
        target_id=flag.student_id,
        changes={"flag_id": str(flag.id), "action": action},
    )
    return flag


async def _clear_primary(db: AsyncSession, student_id: uuid.UUID) -> None:
    await db.execute(
        update(StudentGuardian)
        .where(StudentGuardian.student_id == student_id, StudentGuardian.is_primary.is_(True))
        .values(is_primary=False)
    )
    await db.flush()


async def link(
    db: AsyncSession, student: Student, guardian: Guardian, body: LinkIn, actor_id: uuid.UUID | None
) -> StudentGuardian:
    count = (
        await db.execute(
            select(func.count())
            .select_from(StudentGuardian)
            .where(StudentGuardian.student_id == student.id)
        )
    ).scalar_one()
    primary = body.is_primary or count == 0
    if primary:
        await _clear_primary(db, student.id)
    row = StudentGuardian(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        guardian_id=guardian.id,
        relation=body.relation,
        is_primary=primary,
        can_collect=body.can_collect and not body.restriction,
        gets_messages=body.gets_messages,
        gets_fee_messages=body.gets_fee_messages or primary,
        lives_with=body.lives_with,
        restriction=body.restriction,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "This guardian is already linked to the student", code="people.guardian_linked"
        ) from exc
    if guardian.account_id:
        await permissions.invalidate(db, student.org_id, [guardian.account_id])
    await audit(
        db,
        "people.guardian.linked",
        target_type="student",
        target_id=student.id,
        changes={
            "guardian_id": str(guardian.id),
            "relation": body.relation,
            "primary": primary,
            "restricted": bool(body.restriction),
        },
    )
    await emit(
        db,
        "people.guardian.linked",
        {"student_id": str(student.id), "guardian_id": str(guardian.id)},
    )
    return row


async def change_link(
    db: AsyncSession, row: StudentGuardian, body: LinkPatch, actor_id: uuid.UUID | None
) -> StudentGuardian:
    link_fields = (
        "relation",
        "is_primary",
        "can_collect",
        "gets_messages",
        "gets_fee_messages",
        "lives_with",
        "restriction",
    )
    before = {f: getattr(row, f) for f in link_fields}
    if body.is_primary:
        await _clear_primary(db, row.student_id)
        row.is_primary = True
    elif body.is_primary is False and row.is_primary:
        raise ValidationFailed(
            "Make another guardian primary instead", code="people.primary_needed"
        )
    for f in ("relation", "can_collect", "gets_messages", "gets_fee_messages", "lives_with"):
        v = getattr(body, f)
        if v is not None:
            setattr(row, f, v)
    if body.clear_restriction:
        row.restriction = None
    elif body.restriction:
        row.restriction = body.restriction
    if row.restriction:
        row.can_collect = False
    row.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "people.guardian.link_changed",
        target_type="student",
        target_id=row.student_id,
        changes={
            "guardian_id": str(row.guardian_id),
            # A pickup restriction is private family matter: fingerprinted, never kept.
            **diff(
                before,
                {f: getattr(row, f) for f in link_fields},
                SENSITIVE_FIELDS | {"restriction"},
            ),
        },
    )
    return row


async def unlink(db: AsyncSession, row: StudentGuardian) -> None:
    others = (
        (
            await db.execute(
                select(StudentGuardian).where(
                    StudentGuardian.student_id == row.student_id, StudentGuardian.id != row.id
                )
            )
        )
        .scalars()
        .all()
    )
    if row.is_primary and others:
        others[0].is_primary = True
    guardian = await db.get(Guardian, row.guardian_id)
    await db.delete(row)
    await db.flush()
    if guardian and guardian.account_id:
        await permissions.invalidate(db, row.org_id, [guardian.account_id])
    await audit(
        db,
        "people.guardian.unlinked",
        target_type="student",
        target_id=row.student_id,
        changes={"guardian_id": str(row.guardian_id)},
    )


async def get_link(
    db: AsyncSession, student_id: uuid.UUID, guardian_id: uuid.UUID
) -> StudentGuardian:
    row = (
        await db.execute(
            select(StudentGuardian).where(
                StudentGuardian.student_id == student_id, StudentGuardian.guardian_id == guardian_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def invite(db: AsyncSession, guardian: Guardian, actor_id: uuid.UUID | None) -> UserAccount:
    """A guardian account with the guardian role on self scope. If the phone already signs in
    (a teacher who is also a parent), that account gets the guardian role too."""
    if not guardian.phones and not guardian.email:
        raise ValidationFailed("Add a phone number or email first", code="people.no_contact")
    if guardian.account_id:
        account = await db.get(UserAccount, guardian.account_id)
        assert account is not None
    else:
        ident = guardian.phones[0] if guardian.phones else guardian.email
        found = (
            await db.execute(select(LoginIdentity).where(LoginIdentity.identifier == ident))
        ).scalar_one_or_none()
        if found:
            account = await db.get(UserAccount, found.account_id)
            assert account is not None
        else:
            person = await db.get(Person, guardian.person_id)
            assert person is not None
            account = await create_account(
                db,
                guardian.org_id,
                NewAccount(
                    first_name=person.first_name,
                    last_name=person.last_name,
                    kind="guardian",
                    phone=guardian.phones[0] if guardian.phones else None,
                    email=None if guardian.phones else guardian.email,
                    preferred_language=person.preferred_language,
                    person_id=person.id,
                ),
                created_by=actor_id,
            )
        guardian.account_id = account.id
    role_id = (
        await db.execute(select(Role.id).where(Role.template_key == "guardian"))
    ).scalar_one()
    has = (
        await db.execute(
            select(RoleAssignment.id).where(
                RoleAssignment.account_id == account.id, RoleAssignment.role_id == role_id
            )
        )
    ).first()
    if has is None:
        system = Grantor(None, guardian.org_id, Effective(), system=True)
        await assign(db, system, account.id, role_id, "self", None)
    await db.flush()
    if account.status == "invited":
        await send_invite(db, account)
    await audit(
        db,
        "people.guardian.invited",
        target_type="guardian",
        target_id=guardian.id,
        changes={"account_id": str(account.id)},
    )
    return account


def guardian_out(g: Guardian, p: Person, show_social: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(g.id),
        "first_name": p.first_name,
        "last_name": p.last_name,
        "phones": g.phones,
        "email": g.email,
        "occupation": g.occupation,
        "education_level": g.education_level,
        "address": g.address,
        "account_id": str(g.account_id) if g.account_id else None,
    }
    if show_social:
        out["income_band"] = g.income_band
    return out


def link_out(link: StudentGuardian, show_restriction: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "relation": link.relation,
        "is_primary": link.is_primary,
        "can_collect": link.can_collect,
        "gets_messages": link.gets_messages,
        "gets_fee_messages": link.gets_fee_messages,
        "lives_with": link.lives_with,
        "restricted": link.restriction is not None,
    }
    if show_restriction:
        out["restriction"] = link.restriction
    return out
