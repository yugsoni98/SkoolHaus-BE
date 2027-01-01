"""Names as people type them.

A name is stripped and its runs of spaces, tabs and line breaks become one space, so a
first name of only spaces (or a tab and a line break) is empty and refused instead of
being saved as a blank name, and "Asha  Rao" and " Asha Rao" are the same name.
"""

from typing import Any

from pydantic import BeforeValidator


def clean(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split())
    return value


def clean_or_none(value: Any) -> Any:
    """For a name that may be left out: nothing but spaces is left out."""
    value = clean(value)
    return None if value == "" else value


Clean = BeforeValidator(clean)
CleanOrNone = BeforeValidator(clean_or_none)
