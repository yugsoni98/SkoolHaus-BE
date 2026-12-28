"""Sensitive fields: tag them in a response schema; they are dropped unless the caller holds
the read permission, and every read that goes through is reported for the audit log."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True)
class Sensitive:
    tag: str  # health, counsellor, apaar, bank, contact
    code: str  # permission needed to read it, e.g. "people.student.read_health"


def sensitive_fields(model: type[BaseModel]) -> dict[str, Sensitive]:
    out = {}
    for name, info in model.model_fields.items():
        for meta in info.metadata:
            if isinstance(meta, Sensitive):
                out[name] = meta
    return out


def redact(
    obj: BaseModel,
    can_read: Callable[[str], bool],
    on_read: Callable[[str, Sensitive], None] | None = None,
) -> dict[str, Any]:
    """Dump `obj`, dropping sensitive fields the caller can't read."""
    data = obj.model_dump(mode="json")
    for name, meta in sensitive_fields(type(obj)).items():
        if not can_read(meta.code):
            data.pop(name, None)
        elif on_read is not None and data.get(name) is not None:
            on_read(name, meta)
    return data
