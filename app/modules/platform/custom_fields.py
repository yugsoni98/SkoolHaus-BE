"""School-defined fields: definitions and the validator every entity's writes go through."""

import re
import uuid
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import ValidationFailed
from app.modules.platform.models import CustomFieldDefinition
from app.modules.platform.profile import translatable

ENTITIES = ("school", "section", "student", "guardian", "staff")
FieldType = Literal[
    "text", "number", "date", "single_choice", "multi_choice", "boolean", "phone", "email"
]
# Patterns a school may pick from. Free regular expressions are not accepted, because a
# careless one can make every save slow.
PATTERNS = {
    "digits": r"[0-9]+",
    "letters": r"[A-Za-z ]+",
    "alphanumeric": r"[A-Za-z0-9]+",
    "upper_alphanumeric": r"[A-Z0-9]+",
}
SENSITIVE_TAGS = ("health", "counsellor", "identity", "bank", "contact", "category")


class Choice(BaseModel):
    value: str = Field(min_length=1, max_length=40)
    label: dict[str, str]

    @field_validator("label")
    @classmethod
    def _label(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)


class Rules(BaseModel):
    min_length: int | None = Field(default=None, ge=0, le=1000)
    max_length: int | None = Field(default=None, ge=1, le=1000)
    min: float | None = None
    max: float | None = None
    pattern: Literal["digits", "letters", "alphanumeric", "upper_alphanumeric"] | None = None
    choices: list[Choice] = []


class DefinitionIn(BaseModel):
    entity: Literal["school", "section", "student", "guardian", "staff"]
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    label: dict[str, str]
    field_type: FieldType
    required: bool = False
    rules: Rules = Rules()
    read_permission: str | None = Field(default=None, max_length=80)
    sensitive_tag: (
        Literal["health", "counsellor", "identity", "bank", "contact", "category"] | None
    ) = None
    position: int = 0

    @field_validator("label")
    @classmethod
    def _label(cls, v: dict[str, str]) -> dict[str, str]:
        return translatable(v)

    @model_validator(mode="after")
    def _shape(self) -> "DefinitionIn":
        choice = self.field_type in ("single_choice", "multi_choice")
        if choice and not self.rules.choices:
            raise ValueError("choice fields need at least one choice")
        if not choice and self.rules.choices:
            raise ValueError("only choice fields take choices")
        values = [c.value for c in self.rules.choices]
        if len(values) != len(set(values)):
            raise ValueError("choice values must be different")
        return self


async def definitions(db: AsyncSession, entity: str) -> list[CustomFieldDefinition]:
    rows = await db.execute(
        select(CustomFieldDefinition)
        .where(CustomFieldDefinition.entity == entity, CustomFieldDefinition.status == "active")
        .order_by(CustomFieldDefinition.position, CustomFieldDefinition.key)
    )
    return list(rows.scalars())


def _check_one(d: CustomFieldDefinition, value: Any) -> tuple[Any, str | None]:
    rules = Rules.model_validate(d.rules)
    t = d.field_type
    if t in ("text", "phone", "email"):
        if not isinstance(value, str):
            return None, "must be text"
        value = value.strip()
        if t == "phone" and not re.fullmatch(r"\+?[0-9]{10,15}", value):
            return None, "must be a phone number"
        if t == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            return None, "must be an email address"
        if rules.min_length is not None and len(value) < rules.min_length:
            return None, f"must be at least {rules.min_length} characters"
        if rules.max_length is not None and len(value) > rules.max_length:
            return None, f"must be at most {rules.max_length} characters"
        if len(value) > 1000:
            return None, "is too long"
        if rules.pattern and not re.fullmatch(PATTERNS[rules.pattern], value):
            return None, f"must be {rules.pattern.replace('_', ' ')}"
        return value, None
    if t == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None, "must be a number"
        if rules.min is not None and value < rules.min:
            return None, f"must be at least {rules.min:g}"
        if rules.max is not None and value > rules.max:
            return None, f"must be at most {rules.max:g}"
        return value, None
    if t == "date":
        try:
            return date.fromisoformat(str(value)).isoformat(), None
        except ValueError:
            return None, "must be a date like 2026-04-01"
    if t == "boolean":
        return (value, None) if isinstance(value, bool) else (None, "must be yes or no")
    allowed = {c.value for c in rules.choices}
    if t == "single_choice":
        return (value, None) if value in allowed else (None, "must be one of the choices")
    if not isinstance(value, list) or any(v not in allowed for v in value):
        return None, "must be a list of the choices"
    return sorted(set(value)), None


def validate_values(
    defs: list[CustomFieldDefinition], values: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    """Merge `values` into `current` and check every field; refuses unknown keys. A value of
    None clears an optional field."""
    by_key = {d.key: d for d in defs}
    errors: dict[str, str] = {}
    merged = dict(current)
    for key, value in values.items():
        d = by_key.get(key)
        if d is None:
            errors[key] = "is not a field here"
            continue
        if value is None:
            merged.pop(key, None)
            continue
        clean, error = _check_one(d, value)
        if error:
            errors[key] = error
        else:
            merged[key] = clean
    for d in defs:
        if d.required and merged.get(d.key) in (None, "", []):
            errors.setdefault(d.key, "is required")
    if errors:
        raise ValidationFailed(
            "Some fields need fixing", code="custom_field.invalid", details={"fields": errors}
        )
    return merged


def visible(
    defs: list[CustomFieldDefinition], values: dict[str, Any], can_read: Any
) -> dict[str, Any]:
    """Drop values whose definition needs a permission the caller lacks, and values of
    retired definitions."""
    by_key = {d.key: d for d in defs}
    return {
        k: v
        for k, v in values.items()
        if k in by_key
        and (by_key[k].read_permission is None or can_read(by_key[k].read_permission))
    }


def definition_out(d: CustomFieldDefinition) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "entity": d.entity,
        "key": d.key,
        "label": d.label,
        "field_type": d.field_type,
        "required": d.required,
        "rules": d.rules,
        "read_permission": d.read_permission,
        "sensitive_tag": d.sensitive_tag,
        "position": d.position,
        "status": d.status,
    }


def new_id() -> uuid.UUID:
    from app.core.db.ids import uuid7

    return uuid7()
