"""The answer for a request that loses a unique value to another one.

A service looks whether a tag, a code or a username is free, and a unique key
of the database stands behind the check. Of two requests that find the value
free at the same moment, the database lets one write it. The other has to hear
what the check would have told it a moment later.
"""

from __future__ import annotations

import sqlite3

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..errors import ConflictError

POSTGRESQL_UNIQUE_VIOLATION = "23505"


def _is_unique_violation(error: IntegrityError) -> bool:
    if isinstance(error.orig, sqlite3.IntegrityError):
        return error.orig.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE
    return getattr(error.orig, "sqlstate", None) == POSTGRESQL_UNIQUE_VIOLATION


def flush_unique(session: Session, taken: ConflictError) -> None:
    """Write what is pending, and raise ``taken`` if another request took the value.

    ``taken`` is the error of the check, so the caller flushes nothing else
    that a unique key could refuse. The transaction is over when it is raised.
    """
    try:
        session.flush()
    except IntegrityError as error:
        if not _is_unique_violation(error):
            raise
        session.rollback()
        raise taken from error
