"""Phone numbers to E.164 (+91 by default) and emails to lower case, before any lookup."""

import re

import phonenumbers

from app.core.http.errors import ValidationFailed

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalise_phone(raw: str, region: str = "IN") -> str:
    try:
        number = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException as exc:
        raise ValidationFailed("phone number is not valid") from exc
    if not phonenumbers.is_valid_number(number):
        raise ValidationFailed("phone number is not valid")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def normalise_email(raw: str) -> str:
    email = raw.strip().lower()
    if not _EMAIL.match(email) or len(email) > 254:
        raise ValidationFailed("email is not valid")
    return email


def normalise_identifier(raw: str) -> tuple[str, str]:
    """Returns (kind, identifier) where kind is 'email' or 'phone'."""
    raw = raw.strip()
    if "@" in raw:
        return "email", normalise_email(raw)
    return "phone", normalise_phone(raw)
