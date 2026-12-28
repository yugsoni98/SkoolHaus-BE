"""School profile, week and branding rules."""

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.modules.platform.lists import BOARDS, GRADE_CODES, LANGUAGE_CODES, STATES

DARK_TEXT = "#1F2937"
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _luminance(hex_colour: str) -> float:
    def channel(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def text_colour_for(background: str) -> str | None:
    """The text colour that reads on this background at 4.5:1, or None if neither does."""
    white, dark = contrast(background, "#FFFFFF"), contrast(background, DARK_TEXT)
    best = max(white, dark)
    if best < 4.5:
        return None
    return "#FFFFFF" if white >= dark else DARK_TEXT


class BoardAffiliation(BaseModel):
    board: str
    affiliation_number: str | None = Field(default=None, max_length=30)
    school_number: str | None = Field(default=None, max_length=30)
    grades: list[str] = []

    @field_validator("board")
    @classmethod
    def _board(cls, v: str) -> str:
        if v not in BOARDS:
            raise ValueError(f"board must be one of {', '.join(BOARDS)}")
        return v

    @field_validator("grades")
    @classmethod
    def _grades(cls, v: list[str]) -> list[str]:
        bad = [g for g in v if g not in GRADE_CODES]
        if bad:
            raise ValueError(f"unknown grade levels: {', '.join(bad)}")
        return v


class Address(BaseModel):
    lines: list[str] = Field(default_factory=list, max_length=4)
    city: str | None = Field(default=None, max_length=80)
    district: str | None = Field(default=None, max_length=80)
    state: str | None = None
    pin: str | None = None

    @field_validator("state")
    @classmethod
    def _state(cls, v: str | None) -> str | None:
        if v is not None and v not in STATES:
            raise ValueError("state must be an Indian state or union territory")
        return v

    @field_validator("pin")
    @classmethod
    def _pin(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"[1-9][0-9]{5}", v):
            raise ValueError("PIN code must be 6 digits")
        return v


class Branding(BaseModel):
    logo_key: str | None = Field(default=None, max_length=200)
    icon_key: str | None = Field(default=None, max_length=200)
    primary: str | None = None
    accent: str | None = None

    @field_validator("primary", "accent")
    @classmethod
    def _colour(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not HEX.match(v):
            raise ValueError("colour must look like #1A73E8")
        if text_colour_for(v) is None:
            raise ValueError(
                "text on this colour would be hard to read; pick a darker or lighter shade"
            )
        return v.upper()

    def with_text_colours(self) -> dict[str, Any]:
        out = self.model_dump()
        for k in ("primary", "accent"):
            if out.get(k):
                out[f"on_{k}"] = text_colour_for(out[k])
        return out


def translatable(v: dict[str, str]) -> dict[str, str]:
    """A name in several languages; English is required as the fallback."""
    if not v.get("en", "").strip():
        raise ValueError("an English name is required")
    bad = [k for k in v if k not in LANGUAGE_CODES]
    if bad:
        raise ValueError(f"unknown language codes: {', '.join(bad)}")
    return {k: s.strip() for k, s in v.items() if s.strip()}


class SchoolPatch(BaseModel):
    name: dict[str, str] | None = None
    short_name: dict[str, str] | None = None
    udise_code: str | None = None
    board_affiliations: list[BoardAffiliation] | None = None
    address: Address | None = None
    medium: list[str] | None = None
    timezone: str | None = Field(default=None, max_length=40)
    working_days: list[int] | None = None
    saturdays_off: list[int] | None = None
    branding: Branding | None = None
    custom: dict[str, Any] | None = None

    @field_validator("name", "short_name")
    @classmethod
    def _names(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else translatable(v)

    @field_validator("udise_code")
    @classmethod
    def _udise(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"[0-9]{11}", v):
            raise ValueError("UDISE+ code must be 11 digits")
        return v

    @field_validator("medium")
    @classmethod
    def _medium(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and (not v or any(c not in LANGUAGE_CODES for c in v)):
            raise ValueError("medium must list known language codes")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from zoneinfo import available_timezones

        if v not in available_timezones():
            raise ValueError("unknown timezone")
        return v

    @field_validator("working_days")
    @classmethod
    def _days(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (not v or any(d not in range(7) for d in v)):
            raise ValueError("working days are 0 (Monday) to 6 (Sunday)")
        return None if v is None else sorted(set(v))

    @field_validator("saturdays_off")
    @classmethod
    def _sats(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and any(n not in range(1, 6) for n in v):
            raise ValueError("Saturdays off are counted 1 to 5 within the month")
        return None if v is None else sorted(set(v))


class SchoolDetailOut(BaseModel):
    id: Any
    name: dict[str, str]
    short_name: dict[str, str]
    code: str
    udise_code: str | None
    board_affiliations: list[Any]
    address: dict[str, Any]
    medium: list[str]
    timezone: str
    working_days: list[int]
    saturdays_off: list[int]
    branding: dict[str, Any]
    custom: dict[str, Any]
    status: str
