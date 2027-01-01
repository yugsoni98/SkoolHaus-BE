"""The school's own date and time. Schools keep Indian time, whatever zone the server runs in,
so a payment at 00:30 IST belongs to that day, not the one before it in UTC."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

SCHOOL_TZ = ZoneInfo("Asia/Kolkata")


def school_now() -> datetime:
    return datetime.now(SCHOOL_TZ)


def school_today() -> date:
    return school_now().date()


def school_date(at: datetime) -> date:
    """The school's calendar day for a moment; a naive moment is taken as UTC."""
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.astimezone(SCHOOL_TZ).date()
