"""Row locks, for a check that has to hold until the write that depends on it.

A guard reads first and writes afterwards. Two requests that do both at the
same time each read what was true before the other wrote. A lock taken
before the read makes the second request wait until the first commits, and
then read what it left.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, select, text
from sqlalchemy.orm import Session

from ..database import Base


def lock_row[RowT: Base](
    session: Session,
    model: type[RowT],
    row_id: str,
    *criteria: ColumnElement[bool],
    exclusive: bool,
) -> RowT | None:
    """The row as it is now, locked until the transaction ends.

    ``None`` if it is gone or does not meet the criteria.

    An exclusive lock is for a request that changes or deletes the row. The
    other kind is for one that writes a reference to it: any number of
    requests can hold it together, and the row cannot be deleted meanwhile.

    SQLite has no row locks. An update takes the database's write lock there,
    which every other writer waits for. This one matches no row, so a row that
    does not meet the criteria costs no more work than one that is not there.
    """
    if session.get_bind().dialect.name == "sqlite":
        # The table name comes from the model, never from input.
        session.execute(text(f"UPDATE {model.__tablename__} SET id = id WHERE false"))  # noqa: S608
    row = select(model).filter_by(id=row_id).where(*criteria)
    locked = row.with_for_update() if exclusive else row.with_for_update(read=True, key_share=True)
    return session.scalar(locked.execution_options(populate_existing=True))
