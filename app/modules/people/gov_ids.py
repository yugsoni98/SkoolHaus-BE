"""PEN and APAAR ID, kept like Aadhaar: encrypted with the identity key, the last four
digits in the clear for a masked display, and a keyed index (an HMAC of the number, never a
plain hash) so a pupil can still be found by the number. Only code that needs the number
itself (the pupil's page for those allowed, the UDISE+ and APAAR files, the transfer
certificate) decrypts it."""

from typing import Any

from sqlalchemy import ColumnElement

from app.core.crypto import blind_index, blind_indexes, decrypt_field, encrypt_field
from app.modules.people.models import Student

PEN, APAAR = "pen", "apaar"


def clean(value: str) -> str:
    """The number as stored and fingerprinted: no spaces or dashes."""
    return "".join(value.split()).replace("-", "")


def _sealed(value: str | None, purpose: str) -> tuple[str | None, str | None, str | None]:
    if not value:
        return None, None, None
    digits = clean(value)
    return encrypt_field(digits), blind_index(digits, purpose), digits[-4:]


def set_pen(student: Student, value: str | None) -> None:
    student.pen_enc, student.pen_index, student.pen_last4 = _sealed(value, PEN)


def set_apaar(student: Student, value: str | None) -> None:
    student.apaar_enc, student.apaar_index, student.apaar_last4 = _sealed(value, APAAR)


def pen_of(student: Student) -> str | None:
    return decrypt_field(student.pen_enc) if student.pen_enc else None


def apaar_of(student: Student) -> str | None:
    return decrypt_field(student.apaar_enc) if student.apaar_enc else None


def pen_is(value: str) -> ColumnElement[bool]:
    """Students whose PEN is this number, under any current key."""
    return Student.pen_index.in_(blind_indexes(clean(value), PEN))


def apaar_is(value: str) -> ColumnElement[bool]:
    return Student.apaar_index.in_(blind_indexes(clean(value), APAAR))


def same_pen(student: Student, value: str) -> bool:
    """Whether the student's PEN is this number, without decrypting it."""
    return student.pen_index is not None and student.pen_index in blind_indexes(clean(value), PEN)


def same_apaar(student: Student, value: str) -> bool:
    return student.apaar_index is not None and student.apaar_index in blind_indexes(
        clean(value), APAAR
    )


def mask(last4: str | None) -> str | None:
    return f"XXXXXXXX{last4}" if last4 else None


# The same numbers inside a JSON copy: an application's child, a certificate's fields. The
# plain keys are replaced by <key>_enc and <key>_last4.

JSON_KEYS = ("pen", "apaar_id")


def seal_json(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    for key in JSON_KEYS:
        value = out.pop(key, None)
        if value:
            digits = clean(str(value))
            out[f"{key}_enc"] = encrypt_field(digits)
            out[f"{key}_last4"] = digits[-4:]
    return out


def open_json(data: dict[str, Any], full: bool = True) -> dict[str, Any]:
    """The copy with the numbers back under their own keys: in full, or masked."""
    out = dict(data)
    for key in JSON_KEYS:
        token, last4 = out.pop(f"{key}_enc", None), out.pop(f"{key}_last4", None)
        plain = out.pop(key, None)  # a copy made before the numbers were sealed
        if token:
            out[key] = decrypt_field(token) if full else mask(last4)
        elif plain:
            out[key] = str(plain) if full else mask(str(plain)[-4:])
        else:
            out[key] = None
    return out
