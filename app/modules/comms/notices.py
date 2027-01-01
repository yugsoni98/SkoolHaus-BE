"""Notices: written once, published to a school, some classes or sections, or the staff.
Publishing makes a receipt row for each account reached (parents and pupils with their own
login) and tells them it's there, so the office can see who read it and, where asked, who
acknowledged it. Publishing results makes a notice of its own for the families."""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, ValidationFailed
from app.modules.audit.writer import audit
from app.modules.comms import sender
from app.modules.comms.models import Message, Notice, NoticeReceipt
from app.modules.comms.settings import CommsSettings
from app.modules.identity.models import Person, UserAccount
from app.modules.people.models import Enrolment, Guardian, StaffProfile, Student, StudentGuardian
from app.modules.platform.models import School


@dataclass(frozen=True)
class Reach:
    """One person a notice goes to, through one child. account_id None: no app account, so
    only SMS or WhatsApp can reach them."""

    account_id: uuid.UUID | None
    guardian_id: uuid.UUID | None
    student_id: uuid.UUID | None
    phone: str | None
    email: str | None
    language: str


AUDIENCES = ("school", "classes", "sections", "staff")
TEXT = ("sms", "whatsapp")


def check_audience(audience: str, class_ids: list[Any], section_ids: list[Any]) -> None:
    """A class or section notice names at least one class or section."""
    if audience == "classes" and not class_ids:
        raise ValidationFailed("Pick at least one class", code="comms.notice_audience")
    if audience == "sections" and not section_ids:
        raise ValidationFailed("Pick at least one section", code="comms.notice_audience")


def kids_of(n: Notice) -> Any:
    kids = (
        select(Enrolment.student_id)
        .join(Student, Student.id == Enrolment.student_id)
        .where(
            Student.school_id == n.school_id,
            Student.status == "enrolled",
            Enrolment.status == "active",
        )
    )
    if n.audience == "classes":
        kids = kids.where(Enrolment.class_id.in_([uuid.UUID(str(x)) for x in n.class_ids]))
    elif n.audience == "sections":
        kids = kids.where(Enrolment.section_id.in_([uuid.UUID(str(x)) for x in n.section_ids]))
    return kids


async def families(db: AsyncSession, kids: Any, default_language: str) -> list[Reach]:
    """Each child's guardians who get messages (with an app account or not), and each
    child's own pupil account. One row per person and child."""
    out: list[Reach] = []
    rows = await db.execute(
        select(
            Guardian.account_id,
            Guardian.id,
            StudentGuardian.student_id,
            Guardian.phones,
            Guardian.email,
            Person.preferred_language,
        )
        .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
        .join(Person, Person.id == Guardian.person_id)
        .where(
            StudentGuardian.student_id.in_(kids),
            StudentGuardian.gets_messages.is_(True),
            StudentGuardian.restriction.is_(None),
        )
        .order_by(Guardian.id, StudentGuardian.student_id)
    )
    for acct, gid, sid, phones, email, lang in rows.all():
        phone = str(phones[0]) if phones else None
        out.append(Reach(acct, gid, sid, phone, email, lang or default_language))
    pupils = await db.execute(
        select(UserAccount.id, Student.id, Person.preferred_language)
        .join(UserAccount, UserAccount.person_id == Student.person_id)
        .join(Person, Person.id == Student.person_id)
        .where(
            Student.id.in_(kids),
            UserAccount.kind == "student",
            UserAccount.status.in_(("active", "invited")),
        )
    )
    for acct, sid, lang in pupils.all():
        out.append(Reach(acct, None, sid, None, None, lang or default_language))
    return out


async def reach(db: AsyncSession, n: Notice, default_language: str) -> list[Reach]:
    """Who a notice goes to: the staff, or the families and pupils of its classes. A parent
    of two children in the audience is reached once."""
    if n.audience == "staff":
        rows = await db.execute(
            select(StaffProfile.account_id).where(
                StaffProfile.main_school_id == n.school_id, StaffProfile.status != "left"
            )
        )
        return [Reach(a, None, None, None, None, default_language) for a in rows.scalars()]
    seen: set[Any] = set()
    out = []
    for r in await families(db, kids_of(n), default_language):
        who = r.guardian_id or r.account_id
        if who not in seen:
            seen.add(who)
            out.append(r)
    return out


async def audience(db: AsyncSession, n: Notice) -> list[tuple[uuid.UUID, uuid.UUID | None]]:
    """(account, guardian) pairs the notice reaches in the app."""
    return [
        (r.account_id, r.guardian_id) for r in await reach(db, n, "en") if r.account_id is not None
    ]


async def reached_anyone(db: AsyncSession, n: Notice) -> bool:
    """Whether a published notice got to anyone, in the app or by text."""
    if (
        await db.execute(select(NoticeReceipt.id).where(NoticeReceipt.notice_id == n.id).limit(1))
    ).first():
        return True
    return (
        await db.execute(
            select(Message.id)
            .where(Message.dedupe.like(f"notice:{n.id}:%"), Message.channel != "none")
            .limit(1)
        )
    ).first() is not None


async def _receipts(db: AsyncSession, n: Notice, accounts: set[uuid.UUID]) -> None:
    if accounts:
        await db.execute(
            insert(NoticeReceipt)
            .values(
                [
                    {
                        "id": uuid7(),
                        "org_id": n.org_id,
                        "school_id": n.school_id,
                        "notice_id": n.id,
                        "account_id": a,
                    }
                    for a in sorted(accounts)
                ]
            )
            .on_conflict_do_nothing()
        )


def _channels(n: Notice, cfg: CommsSettings) -> CommsSettings:
    """The school's channel order, kept to the channels picked for this notice."""
    picked = set(n.channels or ["push"])
    return cfg.model_copy(update={"channel_order": [c for c in cfg.channel_order if c in picked]})


async def _send(
    db: AsyncSession,
    n: Notice,
    key: str,
    people: list[Reach],
    values: Any,
    cfg: CommsSettings,
    dedupe: Any,
) -> int:
    """Queues one message per person, grouped by child so WhatsApp consent is checked for
    that child. values and dedupe are functions of the child's id."""
    by_child: dict[uuid.UUID | None, list[sender.Recipient]] = {}
    for r in people:
        langs = tuple(dict.fromkeys([r.language, cfg.default_language, "en"]))
        by_child.setdefault(r.student_id, []).append(
            sender.Recipient(r.guardian_id, r.account_id, r.phone, r.email, langs)
        )
    made = 0
    for sid, recips in by_child.items():
        made += len(
            await sender.queue(
                db, n.org_id, n.school_id, key, sid, recips, values(sid), cfg, dedupe(sid)
            )
        )
    return made


async def publish(
    db: AsyncSession, n: Notice, actor_id: uuid.UUID | None, cfg: CommsSettings
) -> tuple[int, int]:
    """Publishes a notice: an inbox entry for each account reached, and a message to each
    person by the notice's channels (app push by default; SMS or WhatsApp also reach
    parents without the app). A notice that reaches nobody is refused; one published to
    nobody before can be fixed and published again. Returns (in the app, by text only)."""
    if n.status == "published" and await reached_anyone(db, n):
        raise Conflict("This notice is already published", code="comms.notice_published")
    check_audience(n.audience, n.class_ids, n.section_ids)
    people = await reach(db, n, cfg.default_language)
    texting = any(c in TEXT for c in n.channels or [])
    in_app = [r for r in people if r.account_id is not None]
    by_text = [r for r in people if r.account_id is None and texting and r.phone]
    if not in_app and not by_text:
        raise Conflict(
            "Nobody would get this notice: check its classes or sections",
            code="comms.notice_nobody",
        )
    n.status, n.published_at, n.published_by = "published", datetime.now(UTC), actor_id
    await _receipts(db, n, {r.account_id for r in in_app if r.account_id is not None})
    school = await db.get(School, n.school_id)
    assert school is not None
    values = {"school": school.name.get("en", school.code), "title": n.title.get("en", "")}
    await _send(
        db,
        n,
        "notice",
        [*in_app, *by_text],
        lambda _sid: values,
        _channels(n, cfg),
        lambda _sid: f"notice:{n.id}",
    )
    await db.flush()
    reached = len({r.account_id for r in in_app})
    await audit(
        db,
        "comms.notice.published",
        target_type="notice",
        target_id=n.id,
        changes={
            "audience": n.audience,
            "reached": reached,
            "by_text": len(by_text),
            "channels": list(n.channels or ["push"]),
        },
    )
    return reached, len(by_text)


async def results_published(
    db: AsyncSession,
    plan_id: uuid.UUID,
    section_ids: list[str],
    round_: str,
    cfg: CommsSettings,
    by_text: bool,
) -> int:
    """Tells the families (and pupils with their own login) of the sections just published
    that results are out: a notice in their inbox and a message about each child."""
    from app.modules.exams.models import AssessmentPlan, ExamResult

    plan = await db.get(AssessmentPlan, plan_id)
    if plan is None or plan.published_at is None:
        return 0  # taken back before the message went
    kids = [
        r
        for r in (
            await db.execute(
                select(ExamResult.student_id).where(
                    ExamResult.plan_id == plan.id,
                    ExamResult.published.is_(True),
                    ExamResult.section_id.in_([uuid.UUID(x) for x in section_ids]),
                )
            )
        ).scalars()
    ]
    if not kids:
        return 0
    people = await families(
        db, select(Student.id).where(Student.id.in_(kids)), cfg.default_language
    )
    n = Notice(
        id=uuid7(),
        org_id=plan.org_id,
        school_id=plan.school_id,
        title={"en": f"Results: {plan.name}", "hi": f"परिणाम: {plan.name}"},
        body={
            "en": f"The {plan.name} results are published. Open Results to see the report card.",
            "hi": f"{plan.name} के परिणाम घोषित हो गए हैं। रिपोर्ट कार्ड परिणाम में देखें।",
        },
        audience="results",
        class_ids=[str(plan.class_id)],
        section_ids=list(section_ids),
        needs_ack=False,
        channels=["push", *(TEXT if by_text else ())],
        status="published",
        published_at=datetime.now(UTC),
    )
    db.add(n)
    await db.flush()
    in_app = [r for r in people if r.account_id is not None]
    await _receipts(db, n, {r.account_id for r in in_app if r.account_id is not None})
    names = {
        sid: first
        for sid, first in (
            await db.execute(
                select(Student.id, Person.first_name)
                .join(Person, Person.id == Student.person_id)
                .where(Student.id.in_(kids))
            )
        ).all()
    }
    school = await db.get(School, plan.school_id)
    assert school is not None
    texting = by_text
    made = await _send(
        db,
        n,
        "results_published",
        [r for r in people if r.account_id is not None or (texting and r.phone)],
        lambda sid: {
            "school": school.name.get("en", school.code),
            "student": names.get(sid, ""),
            "exam": plan.name,
        },
        _channels(n, cfg),
        # one message per person, child and publishing; kept short for the dedupe column
        lambda sid: (
            "results:" + hashlib.sha256(f"{plan.id}:{round_}:{sid}".encode()).hexdigest()[:32]
        ),
    )
    await audit(
        db,
        "comms.results.announced",
        target_type="assessment_plan",
        target_id=plan.id,
        school_id=plan.school_id,
        changes={
            "notice_id": str(n.id),
            "sections": list(section_ids),
            "reached": len({r.account_id for r in in_app}),
            "messages": made,
        },
    )
    return made


async def receipts(db: AsyncSession, n: Notice) -> dict[str, Any]:
    total, read, acked = (
        await db.execute(
            select(
                func.count(), func.count(NoticeReceipt.read_at), func.count(NoticeReceipt.acked_at)
            ).where(NoticeReceipt.notice_id == n.id)
        )
    ).one()
    return {
        "notice_id": str(n.id),
        "reached": int(total),
        "read": int(read),
        "acknowledged": int(acked),
        "needs_ack": n.needs_ack,
    }


def notice_out(n: Notice, receipt: NoticeReceipt | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(n.id),
        "school_id": str(n.school_id),
        "title": n.title,
        "body": n.body,
        "audience": n.audience,
        "class_ids": n.class_ids,
        "section_ids": n.section_ids,
        "needs_ack": n.needs_ack,
        "channels": list(n.channels or ["push"]),
        "status": n.status,
        "published_at": n.published_at.isoformat() if n.published_at else None,
    }
    if receipt is not None:
        out["read_at"] = receipt.read_at.isoformat() if receipt.read_at else None
        out["acked_at"] = receipt.acked_at.isoformat() if receipt.acked_at else None
    return out
