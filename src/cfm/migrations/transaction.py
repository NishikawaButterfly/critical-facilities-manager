"""The transaction a migration run is held to.

``env.py`` makes every run one transaction. A revision script has the run's
connection in its hands, though, and can end that transaction early:

- ``commit()`` on the connection makes half a run permanent;
- ``rollback()`` on it undoes the run so far, and so does the ``rollback()``
  of an ORM session bound to it, which a failed flush calls by itself.
  SQLAlchemy begins another transaction for the next statement, but Alembic
  commits only the one it began, so the run would report success without its
  stamp;
- in the database itself, a ``COMMIT`` or ``ROLLBACK`` statement ends it, and
  on SQLite so do some errors: a conflict resolved with ``ROLLBACK``, or
  ``RAISE(ROLLBACK)`` in a trigger. SQLAlchemy still counts the transaction as
  open, and on SQLite each later statement would be committed on its own;
- PostgreSQL's ``COMMIT AND CHAIN`` ends it and begins another at once, and so
  can a script or a call on the driver's own connection. A transaction is open
  afterwards, for SQLAlchemy and for the driver, but it is not the run's.

:class:`MigrationRun` refuses a ``commit()`` before it reaches the database,
and stops the run at the next statement once SQLAlchemy or the driver says
that its transaction is over. For what neither can tell, the database is the
witness: the run sets a savepoint before the first revision and releases it
after the last one, just before it is committed. A savepoint is gone once its
transaction has ended, whatever ended it, or has been rolled back past it, so a
run that cannot release its own is refused.

A revision can still undo part of its own work in a savepoint, with
``begin_nested()``, and can still run what cannot be inside a transaction in
Alembic's ``autocommit_block()``, which commits the run so far. The rest of the
run is held to the transaction Alembic begins after the block, with a savepoint
set in that one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any
from uuid import uuid4

from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import Connection, RootTransaction, event
from sqlalchemy.exc import DBAPIError

_COMMIT_REFUSED = (
    "Refusing to commit part of a run: a revision tried to commit the run's transaction "
    "before the run was over, and everything done in it has been rolled back. A run is "
    "committed as a whole, so leave the commit() out. What cannot run inside a transaction "
    "goes in op.get_context().autocommit_block(), which commits what ran before it."
)

_ROLLED_BACK = (
    "Refusing to go on: the run's transaction has ended, so nothing the run does from here "
    "would be part of it. rollback() on the connection ends it and undoes all of it, and so "
    "does the rollback() of an ORM session bound to the connection, which a failed flush calls "
    "by itself. A commit() or rollback() inside op.get_context().autocommit_block() keeps "
    "Alembic from beginning the transaction that follows the block. Let the error end the run, "
    "or put what may fail inside begin_nested(), which undoes only that part."
)

_ENDED_IN_THE_DATABASE = (
    "Refusing to go on: the migration's transaction ended before the run did, so nothing the "
    "run does from here would be part of it. A COMMIT or ROLLBACK statement ends it, and what "
    "ran before a COMMIT stays in the database; sqlite3's executescript() can issue a COMMIT "
    "of its own. On SQLite some errors roll back the whole transaction as well, a conflict "
    "resolved with ROLLBACK or RAISE(ROLLBACK) in a trigger among them: a revision has to let "
    "such an error end the run."
)

_SAVEPOINT_GONE = (
    "Refusing to commit: the savepoint that the run set at its start is gone. Either the "
    "transaction that is open now is another one, or this one has been rolled back to before "
    "the run. What a revision committed on the way stays in the database. COMMIT AND CHAIN "
    "ends the run's transaction like this, and so do a script that issues a BEGIN after a "
    "COMMIT, a commit() or rollback() on the driver's own connection, and a second SQLAlchemy "
    "connection that shares it. Leave the run's transaction to the run."
)


def _open_in_the_driver(connection: Connection) -> bool:
    """Whether the driver has a transaction open, whatever SQLAlchemy counts.

    It cannot say whether that transaction is still the run's.
    """
    driver_connection = connection.connection.driver_connection
    if connection.dialect.name == "sqlite":
        return bool(getattr(driver_connection, "in_transaction", False))
    status = getattr(getattr(driver_connection, "info", None), "transaction_status", None)
    return getattr(status, "name", None) != "IDLE"


def _has_no_such_savepoint(error: DBAPIError) -> bool:
    """Whether a savepoint could not be released because there is none of that name.

    PostgreSQL has a code for it. SQLite answers with its general one, and with
    others when it has the savepoint but cannot release it yet.
    """
    return (
        getattr(error.orig, "sqlstate", None) == "3B001"
        or getattr(error.orig, "sqlite_errorcode", None) == sqlite3.SQLITE_ERROR
    )


def _reopen_for_the_rollback(connection: Connection) -> None:
    """Begin a transaction on an ``autocommit=False`` connection that has lost its own.

    In that mode sqlite3 expects to be inside a transaction at all times, and
    its rollback() fails when it is not. That error would take the place of the
    one that stopped the run, and would leave the connection outside any
    transaction, with each later statement committed as it ran.
    """
    if connection.dialect.name != "sqlite" or connection.closed or connection.invalidated:
        return
    driver_connection: Any = connection.connection.driver_connection
    autocommit_off = getattr(driver_connection, "autocommit", None) is False
    if autocommit_off and not driver_connection.in_transaction:
        driver_connection.execute("BEGIN")


class MigrationRun:
    """A run of the migrations over ``connection``, held to one transaction.

    ``env.py`` creates it before Alembic begins a transaction, so one that is
    open by then was begun by whoever handed the connection over.
    """

    def __init__(self, connection: Connection, migration_context: MigrationContext) -> None:
        self._connection = connection
        self._context = migration_context
        self._alembics_autocommit_block = migration_context.autocommit_block
        self._callers_transaction = connection.get_transaction()
        self._callers_level = connection.get_execution_options().get("isolation_level")
        # A random name, so that the savepoint of another run, or one that a
        # revision sets, is not taken for this run's.
        self._savepoint = f"cfm_migration_run_{uuid4().hex}"
        self._transaction: RootTransaction | None = None
        self._in_autocommit_block = False
        self._interrupted_a_begin = False

    @contextmanager
    def held_to_its_transaction(self) -> Iterator[None]:
        """Stop the run if a revision ends the transaction that the connection is in."""
        connection = self._connection
        self._hold(connection.get_transaction())
        event.listen(connection, "before_cursor_execute", self._check_statement)
        event.listen(connection, "commit", self._refuse_commit)
        # op.get_context() gives a revision this same object, and so the run's block.
        self._context.autocommit_block = self._autocommit_block  # type: ignore[method-assign]
        try:
            yield
            self._check()
            self._release()
        finally:
            del self._context.autocommit_block
            event.remove(connection, "commit", self._refuse_commit)
            event.remove(connection, "before_cursor_execute", self._check_statement)
            _reopen_for_the_rollback(connection)

    @contextmanager
    def nothing_left_pending(self) -> Iterator[None]:
        """After a run that failed, hand the connection back as it came.

        Alembic rolls back the transaction it began, but not one that SQLAlchemy
        began once a revision had ended that one. And when a reader makes the
        run's own COMMIT fail, SQLite keeps the transaction open and SQLAlchemy
        sends the driver no rollback, so a caller that went on using the
        connection could commit the failed run along with its own later work. A
        transaction the caller began is the caller's to end, as long as it is
        still open.

        The other two things that a failed run can leave would keep the
        caller's own rollback() from undoing anything: AUTOCOMMIT, after an
        ``autocommit_block()`` that Alembic could not leave, and a transaction
        that a refusal kept SQLAlchemy from beginning, after which it begins
        none by itself until one has been begun explicitly.
        """
        connection = self._connection
        try:
            yield
        except BaseException:
            callers = self._callers_transaction
            ended = callers is None or not callers.is_active
            if ended and not (connection.closed or connection.invalidated):
                connection.rollback()
                connection.connection.rollback()
                if connection.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
                    connection.execution_options(
                        isolation_level=self._callers_level or connection.default_isolation_level
                    )
                if self._interrupted_a_begin:
                    # Whatever comes of it, what stopped the run is reported.
                    with suppress(Exception):
                        connection.begin().rollback()
            raise

    def _hold(self, transaction: RootTransaction | None) -> None:
        """Hold the run, from here on, to ``transaction``, with a savepoint set in it.

        With none, or one that is over, the run's next statement is refused.
        """
        self._transaction = None
        try:
            if transaction is not None and transaction.is_active:
                self._connection.exec_driver_sql(f"SAVEPOINT {self._savepoint}")
                self._transaction = transaction
        finally:
            self._in_autocommit_block = False

    def _check(self) -> None:
        """Raise if SQLAlchemy or the driver says that the run's transaction is over."""
        if self._transaction is None or not self._transaction.is_active:
            raise CommandError(_ROLLED_BACK)
        if not _open_in_the_driver(self._connection):
            raise CommandError(_ENDED_IN_THE_DATABASE)

    def _release(self) -> None:
        """Raise unless the database still has the run's savepoint, and so its transaction.

        Called right before a commit, the run's own or the one that opens an
        ``autocommit_block()``, which would commit whatever transaction is open.
        """
        try:
            self._connection.exec_driver_sql(f"RELEASE SAVEPOINT {self._savepoint}")
        except DBAPIError as error:
            if _has_no_such_savepoint(error):
                raise CommandError(_SAVEPOINT_GONE) from error
            raise

    def _check_statement(self, connection: Connection, *_statement: Any) -> None:
        if self._in_autocommit_block:
            return
        if connection.get_transaction() is None:
            # The run's transaction is over. Either SQLAlchemy is beginning
            # another, and this comes from the engine's 'begin' event, or it
            # has failed to and no longer tries. An error raised in that event
            # is such a failure, and nothing_left_pending() makes up for it.
            self._interrupted_a_begin = True
        self._check()

    def _refuse_commit(self, connection: Connection) -> None:
        if self._in_autocommit_block:
            return
        try:
            self._check()
        finally:
            # SQLAlchemy considers a transaction over once its commit has
            # raised, and then sends the driver no rollback, not even when
            # asked to.
            _reopen_for_the_rollback(connection)
            connection.connection.rollback()
        raise CommandError(_COMMIT_REFUSED)

    @contextmanager
    def _autocommit_block(self) -> Iterator[None]:
        """Alembic's block, with the run held to the transaction Alembic begins after it."""
        if not self._in_autocommit_block:
            self._check()
        if self._in_autocommit_block or self._callers_transaction is not None:
            # Alembic refuses a block while the transaction of another one is
            # open, and one inside a transaction that it did not begin, and
            # leaves what is open as it is.
            with self._alembics_autocommit_block():
                yield
            return
        self._release()
        self._in_autocommit_block = True
        inside: RootTransaction | None = None
        try:
            with self._alembics_autocommit_block():
                try:
                    yield
                finally:
                    inside = self._connection.get_transaction()
        finally:
            # Once a revision has ended the transaction of the block itself,
            # Alembic fails on its way out and begins none for the rest of the
            # run. What is open then was already open inside the block.
            after = self._connection.get_transaction()
            self._hold(None if after is inside else after)
