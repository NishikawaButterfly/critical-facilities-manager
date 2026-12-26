"""Row locks, for a check that has to hold until the write that depends on it.

A guard reads first and writes afterwards. Two requests that do both at the
same time each read what was true before the other wrote. A lock taken
before the read makes the second request wait until the first commits, and
then read what it left.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database import Base


def lock_row[RowT: Base](
    session: Session, model: type[RowT], row_id: str, *, exclusive: bool
) -> RowT | None:
    """The row as it is now, locked until the transaction ends, or ``None`` if it is gone.

    An exclusive lock is for a request that changes or deletes the row. The
    other kind is for one that writes a reference to it: any number of
    requests can hold it together, and the row cannot be deleted meanwhile.

    SQLite has no row locks. An update that changes nothing takes the
    database's write lock there, which every other writer waits for.
    """
    if session.get_bind().dialect.name == "sqlite":
        # The table name comes from the model, never from input.
        session.execute(
            text(f"UPDATE {model.__tablename__} SET id = id WHERE id = :id"),  # noqa: S608
            {"id": row_id},
        )
    return session.get(
        model,
        row_id,
        populate_existing=True,
        with_for_update=True if exclusive else {"read": True, "key_share": True},
    )
