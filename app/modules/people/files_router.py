"""/api/v1/files/download: a short-lived, account-bound ticket opens one private file."""

import re

from fastapi import APIRouter, Response

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.files import storage
from app.core.files.models import FileObject
from app.core.http.errors import NotFound
from app.modules.audit.writer import audit

router = APIRouter()


def _disposition(name: str | None) -> str:
    """attachment, with the file's own name where it has one (exports made by a job)."""
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "-", name or "").strip(" .-")[:120]
    return f'attachment; filename="{safe}"' if safe else "attachment"


@router.get("/download")
async def download(t: str) -> Response:
    org_id, file_id, account_id = storage.check_token(t)
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        row = await db.get(FileObject, file_id)
        if row is None:
            raise NotFound(code="file.not_found")
        data = await storage.read(row)
        await audit(
            db,
            "file.downloaded",
            org_id=org_id,
            target_type="file",
            target_id=file_id,
            actor_account_id=account_id,
            actor_kind="account",
        )
    return Response(
        data,
        media_type=row.content_type,
        headers={
            "Content-Disposition": _disposition(row.original_name),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
