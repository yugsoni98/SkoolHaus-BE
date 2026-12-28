"""Platform reacts to its own events. B0 only logs them, to prove the flow end to end."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events.handlers import on
from app.core.logging import get_logger

log = get_logger(__name__)


@on("school.created")
async def log_school_created(session: AsyncSession, payload: dict[str, Any]) -> None:
    log.info("school_created_handled", school_id=payload.get("school_id"))
