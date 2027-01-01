"""A change may not clear a field the record can't be without.

A PATCH that sends `"name": null` used to be saved: JSON columns keep a JSON null even
when they are NOT NULL, so the record was stored without its name and crashed later
screens (adding a section to that class, a pupil's transfer certificate). Before every
flush, a changed attribute whose column may not be empty is refused with 422 if it was
set to None.
"""

from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session, UOWTransaction

from app.core.http.errors import ValidationFailed


@event.listens_for(Session, "before_flush")
def _refuse_clearing_required(session: Session, _flush: UOWTransaction, _i: Any) -> None:
    for obj in session.dirty:
        state = inspect(obj)
        mapper = state.mapper
        for attr in state.attrs:
            hist = attr.history
            if not hist.added or hist.added[-1] is not None:
                continue
            prop = mapper.attrs.get(attr.key)
            columns = getattr(prop, "columns", None)
            if not columns:
                continue
            column = columns[0]
            if not column.nullable:
                raise ValidationFailed(
                    f"{attr.key.replace('_', ' ').capitalize()} can't be left empty",
                    code="request.field_required",
                    details={"field": attr.key},
                )
