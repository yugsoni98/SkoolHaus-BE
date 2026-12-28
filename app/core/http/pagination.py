"""Cursor pagination on UUIDv7 ids: stable, fast on big tables, no offsets."""

import base64
import uuid
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select

from app.core.http.errors import ValidationFailed

MAX_LIMIT = 200


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


def encode_cursor(last_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(last_id.bytes).decode().rstrip("=")


def decode_cursor(cursor: str) -> uuid.UUID:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        return uuid.UUID(bytes=raw)
    except ValueError as exc:
        raise ValidationFailed("cursor is not valid") from exc


def paginate(stmt: Select[Any], id_column: Any, cursor: str | None, limit: int) -> Select[Any]:
    if not 1 <= limit <= MAX_LIMIT:
        raise ValidationFailed(f"limit must be between 1 and {MAX_LIMIT}")
    if cursor:
        stmt = stmt.where(id_column > decode_cursor(cursor))
    return stmt.order_by(id_column).limit(limit + 1)


def page_from_rows[T](rows: list[T], limit: int, id_of: Any) -> tuple[list[T], str | None]:
    if len(rows) > limit:
        rows = rows[:limit]
        return rows, encode_cursor(id_of(rows[-1]))
    return rows, None
