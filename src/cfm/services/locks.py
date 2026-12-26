"""Row locks, for a check that has to hold until the write that depends on it.

A guard reads first and writes afterwards. Two requests that do both at the
same time each read what was true before the other wrote. A lock taken
before the read makes the second request wait until the first commits, and
then read what it left.

docs/architecture/locks.md has the order in which locks are taken.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import ColumnElement, inspect, select, text
from sqlalchemy.orm import Session

from ..database import Base


def _take_write_lock(session: Session, model: type[Base]) -> None:
    """Take the lock that every other writer waits for on SQLite, which has no row locks.

    An update takes it. This one matches no row, so it costs the same however
    many rows there are.
    """
    if session.get_bind().dialect.name == "sqlite":
        # The table name comes from the model, never from input.
        session.execute(text(f"UPDATE {model.__tablename__} SET id = id WHERE false"))  # noqa: S608


def lock_row[RowT: Base](
    session: Session,
    model: type[RowT],
    row_id: str,
    *criteria: ColumnElement[bool],
    exclusive: bool,
) -> RowT | None:
    """The row as it is now, locked until the transaction ends.

    ``None`` if it is gone or does not meet the criteria. If the session has
    the row already, that object is brought up to date and returned.

    An exclusive lock is for a request that changes or deletes the row. The
    other kind is for one that writes a reference to it, or relies on what it
    says: any number of requests can hold it together, and no request can take
    the exclusive one meanwhile.
    """
    _take_write_lock(session, model)
    row = select(model).filter_by(id=row_id).where(*criteria)
    locked = row.with_for_update() if exclusive else row.with_for_update(read=True, key_share=True)
    return session.scalar(locked.execution_options(populate_existing=True))


def lock_rows[RowT: Base](
    session: Session, model: type[RowT], *criteria: ColumnElement[bool]
) -> Sequence[RowT]:
    """The rows that meet the criteria, each locked exclusively as :func:`lock_row` does.

    This is for a check that reads other rows than the one it leads to write.
    Requests that must not pass it together lock a row that they have in
    common. The locks are taken in the order of the ids, so that two requests
    with several rows in common do not wait for each other.
    """
    _take_write_lock(session, model)
    rows = select(model).where(*criteria).order_by(*inspect(model).primary_key)
    locked = rows.with_for_update().execution_options(populate_existing=True)
    return session.scalars(locked).all()
