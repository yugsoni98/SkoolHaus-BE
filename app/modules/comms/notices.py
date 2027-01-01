"""Notices: written once, published to a school, some classes or sections, or the staff.
Publishing makes a receipt row for each account reached and tells them it's there, so the
office can see who read it and, where asked, who acknowledged it."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.http.errors import Conflict
from app.modules.audit.writer import audit
from app.modules.comms import sender
from app.modules.comms.models import Notice, NoticeReceipt
from app.modules.comms.settings import CommsSettings
from app.modules.people.models import Enrolment, Guardian, StaffProfile, Student, StudentGuardian
from app.modules.platform.models import School


async def audience(db: AsyncSession, n: Notice) -> list[tuple[uuid.UUID, uuid.UUID | None]]:
    """(account, guardian) pairs. Guardians reached through their children, staff directly."""
    if n.audience == "staff":
        rows = await db.execute(
            select(StaffProfile.account_id).where(
                StaffProfile.main_school_id == n.school_id, StaffProfile.status != "left"
            )
        )
        return [(a, None) for a in rows.scalars()]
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
        kids = kids.where(Enrolment.class_id.in_([uuid.UUID(x) for x in n.class_ids]))
    elif n.audience == "sections":
        kids = kids.where(Enrolment.section_id.in_([uuid.UUID(x) for x in n.section_ids]))
    pairs = await db.execute(
        select(Guardian.account_id, Guardian.id)
        .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
        .where(
            StudentGuardian.student_id.in_(kids),
            StudentGuardian.gets_messages.is_(True),
            StudentGuardian.restriction.is_(None),
            Guardian.account_id.is_not(None),
        )
        .distinct()
    )
    return [(a, g) for a, g in pairs.all() if a is not None]


async def publish(
    db: AsyncSession, n: Notice, actor_id: uuid.UUID | None, cfg: CommsSettings
) -> int:
    if n.status == "published":
        raise Conflict("This notice is already published", code="comms.notice_published")
    n.status, n.published_at, n.published_by = "published", datetime.now(UTC), actor_id
    people = await audience(db, n)
    if people:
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
                    for a, _ in people
                ]
            )
            .on_conflict_do_nothing()
        )
    school = await db.get(School, n.school_id)
    assert school is not None
    # An app push to those who have the app; no paid channel for a notice.
    only_push = cfg.model_copy(update={"channel_order": ["push"]})
    recips = [sender.Recipient(g, a, None, None, (cfg.default_language, "en")) for a, g in people]
    await sender.queue(
        db,
        n.org_id,
        n.school_id,
        "notice",
        None,
        recips,
        {"school": school.name.get("en", school.code), "title": n.title.get("en", "")},
        only_push,
        f"notice:{n.id}",
    )
    await db.flush()
    await audit(
        db,
        "comms.notice.published",
        target_type="notice",
        target_id=n.id,
        changes={"audience": n.audience, "reached": len(people)},
    )
    return len(people)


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
        "status": n.status,
        "published_at": n.published_at.isoformat() if n.published_at else None,
    }
    if receipt is not None:
        out["read_at"] = receipt.read_at.isoformat() if receipt.read_at else None
        out["acked_at"] = receipt.acked_at.isoformat() if receipt.acked_at else None
    return out
