"""The records that the body of a request names."""

from __future__ import annotations

from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from ..database import Base
from ..errors import RuleViolationError
from .locks import lock_row


def referenced[RowT: Base](
    session: Session,
    model: type[RowT],
    row_id: str,
    readable: ColumnElement[bool],
    *,
    name: str,
    error_code: str,
) -> RowT:
    """The record that a request names in its body, if the caller may read it.

    A record outside the caller's grants answers exactly what a missing one
    answers. The services take the record and not its id, so nothing can be
    written about one that was not looked up here. It cannot be deleted until
    the transaction ends, so what is written cannot be left pointing at nothing.
    """
    row = lock_row(session, model, row_id, readable, exclusive=False)
    if row is None:
        raise RuleViolationError(f"{name} {row_id} was not found.", error_code=error_code)
    return row
