"""The migration chain must reproduce exactly the schema the models declare.

The comparisons run on SQLite, the same backend the rest of the suite uses.
Normalisations applied before comparing (each is benign):

- the ``alembic_version`` bookkeeping table is excluded;
- SQLite's internal ``sqlite_autoindex_*`` indexes are excluded;
- unique constraints compare by their column tuple, because SQLite does not
  preserve names for constraints declared inline on a column;
- foreign keys compare by (referred table, columns, referred columns,
  ondelete) since SQLite reports no constraint names for them.

Everything else — table set, column names, compiled column types,
nullability, server defaults, primary keys, and named indexes — must match
exactly.

The tests at the end of the module are about what a run of the chain
guarantees rather than what it builds: a run is one transaction, so a
failure anywhere in it leaves the schema and the revision stamp where the
run started. Those that take ``database_url`` follow the session's database,
SQLite by default and the PostgreSQL server in CI's PostgreSQL job, because
the guarantee has to hold on both. Those that need a failure inject a
failing revision after head into a copy of the packaged scripts, so the
``env.py`` under test is always the one in this tree.
"""

from __future__ import annotations

import gc
import io
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError, InvalidRequestError, OperationalError
from sqlalchemy.pool import StaticPool

from cfm.config import Settings
from cfm.database import Base, build_engine
from cfm.main import create_app
from cfm.migrate import (
    SCRIPTS_PATH,
    SchemaOutOfDateError,
    build_alembic_config,
    current_revision,
    ensure_fresh_schema,
    head_revision,
    upgrade_to_head,
)


def _sqlite_url(tmp_path: Path, name: str) -> str:
    return f"sqlite:///{(tmp_path / name).as_posix()}"


def _schema_snapshot(engine: Engine) -> dict[str, Any]:
    """The inspected schema as plain comparable data."""
    inspector = inspect(engine)
    snapshot: dict[str, Any] = {}
    for table in sorted(inspector.get_table_names()):
        if table == "alembic_version":
            continue
        columns = {
            column["name"]: (
                column["type"].compile(engine.dialect),
                column["nullable"],
                column["default"],
            )
            for column in inspector.get_columns(table)
        }
        primary_key = tuple(inspector.get_pk_constraint(table)["constrained_columns"])
        foreign_keys = sorted(
            (
                foreign_key["referred_table"],
                tuple(foreign_key["constrained_columns"]),
                tuple(foreign_key["referred_columns"]),
                (foreign_key["options"] or {}).get("ondelete"),
            )
            for foreign_key in inspector.get_foreign_keys(table)
        )
        uniques = sorted(
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(table)
        )
        indexes = sorted(
            (index["name"], tuple(index["column_names"]), bool(index["unique"]))
            for index in inspector.get_indexes(table)
            if not (index["name"] or "").startswith("sqlite_autoindex")
        )
        snapshot[table] = {
            "columns": columns,
            "primary_key": primary_key,
            "foreign_keys": foreign_keys,
            "uniques": uniques,
            "indexes": indexes,
        }
    return snapshot


def test_upgrade_head_matches_the_create_all_schema(tmp_path: Path) -> None:
    """A fresh database migrated to head equals what the models declare."""
    reference_engine = build_engine(_sqlite_url(tmp_path, "via-create-all.db"))
    try:
        Base.metadata.create_all(reference_engine)
        expected = _schema_snapshot(reference_engine)
    finally:
        reference_engine.dispose()

    migrated_url = _sqlite_url(tmp_path, "via-migrations.db")
    upgrade_to_head(migrated_url)
    migrated_engine = build_engine(migrated_url)
    try:
        actual = _schema_snapshot(migrated_engine)
    finally:
        migrated_engine.dispose()

    assert expected, "create_all produced no tables; the reference side is broken"
    assert actual == expected


def test_autogenerate_after_upgrade_head_is_empty(tmp_path: Path) -> None:
    """Autogenerate against a migrated database detects no drift."""
    url = _sqlite_url(tmp_path, "autogenerate.db")
    upgrade_to_head(url)
    engine = build_engine(url)
    try:
        with engine.connect() as connection:
            migration_context = MigrationContext.configure(
                connection,
                opts={"compare_type": True, "compare_server_default": True},
            )
            diff = compare_metadata(migration_context, Base.metadata)
    finally:
        engine.dispose()
    assert diff == []


def test_upgrade_head_stamps_the_head_revision(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path, "stamped.db")
    upgrade_to_head(url)
    assert head_revision() is not None
    assert current_revision(url) == head_revision()


@pytest.mark.anyio
async def test_startup_refuses_an_empty_unmigrated_database(tmp_path: Path) -> None:
    """Without auto-upgrade the application must not invent a schema."""
    settings = Settings(
        database_url=_sqlite_url(tmp_path, "empty.db"),
        docs_enabled=False,
        db_auto_upgrade=False,
    )
    application = create_app(settings)
    with pytest.raises(SchemaOutOfDateError, match="alembic upgrade head"):
        async with application.router.lifespan_context(application):
            pass  # pragma: no cover - startup must fail before this point


@pytest.mark.anyio
async def test_startup_refuses_a_pre_migration_schema(tmp_path: Path) -> None:
    """A create_all database without a stamp gets the adoption message."""
    url = _sqlite_url(tmp_path, "legacy.db")
    engine = build_engine(url)
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()
    settings = Settings(database_url=url, docs_enabled=False, db_auto_upgrade=False)
    application = create_app(settings)
    with pytest.raises(SchemaOutOfDateError, match="alembic stamp 0001"):
        async with application.router.lifespan_context(application):
            pass  # pragma: no cover - startup must fail before this point


@pytest.mark.anyio
async def test_startup_auto_upgrades_when_enabled(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path, "auto.db")
    settings = Settings(database_url=url, docs_enabled=False, db_auto_upgrade=True)
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        assert current_revision(url) == head_revision()


@pytest.mark.anyio
async def test_startup_accepts_a_migrated_database(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path, "migrated.db")
    upgrade_to_head(url)
    settings = Settings(database_url=url, docs_enabled=False, db_auto_upgrade=False)
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        pass


def test_ensure_fresh_schema_migrates_an_empty_database(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path, "fresh.db")
    ensure_fresh_schema(url)
    assert current_revision(url) == head_revision()


def test_upgrade_from_0001_carries_users_to_installation_scope(tmp_path: Path) -> None:
    """Users that existed before 0002 keep installation-wide write authority.

    The pre-0002 data is created against the real 0001 schema, then migrated
    forward; every user must come out holding exactly one installation-wide
    site grant, so existing tokens behave exactly as they did before.
    """
    url = _sqlite_url(tmp_path, "carry.db")
    config = build_alembic_config(url)
    command.upgrade(config, "0001")

    engine = build_engine(url)
    try:
        with engine.begin() as connection:
            for user_id, username, role in (
                ("user-a", "ada-eng", "engineer"),
                ("user-b", "ben-admin", "admin"),
            ):
                connection.execute(
                    text(
                        "INSERT INTO users (id, username, display_name, role, is_active,"
                        " created_at, updated_at) VALUES (:id, :username, :name, :role, 1,"
                        " '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                    ),
                    {"id": user_id, "username": username, "name": username, "role": role},
                )
    finally:
        engine.dispose()

    command.upgrade(config, "head")

    engine = build_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT user_id, site_id FROM site_grants ORDER BY user_id")
            ).all()
        columns = {column["name"] for column in inspect(engine).get_columns("audit_entries")}
    finally:
        engine.dispose()
    assert rows == [("user-a", None), ("user-b", None)]
    assert "scope" in columns


def test_ensure_fresh_schema_refuses_a_pre_migration_database(tmp_path: Path) -> None:
    """Migrating over unstamped tables would fail at the first of them; refuse instead."""
    url = _sqlite_url(tmp_path, "legacy-fresh.db")
    engine = build_engine(url)
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()
    with pytest.raises(SchemaOutOfDateError, match="alembic stamp 0001"):
        ensure_fresh_schema(url)


# --- A run of the chain is one transaction ---------------------------------

INJECTED_REVISION = "injected"

_INJECTED_SCRIPT = '''"""Injected after head by tests/test_migrations.py.

Revision ID: {revision}
Revises: {down_revision}
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = {revision!r}
down_revision = {down_revision!r}
branch_labels = None
depends_on = None


def upgrade() -> None:
{body}


def downgrade() -> None:
    pass
'''

_ADD_A_COLUMN = 'op.add_column("audit_entries", sa.Column("injected_note", sa.Text()))'
_CREATE_A_TABLE = (
    'op.create_table("injected_table", sa.Column("id", sa.Integer(), primary_key=True))'
)
_RAISE = 'raise RuntimeError("injected failure after DDL")'
_INSERT_A_ROW = 'op.execute("INSERT INTO injected_table (id) VALUES (1)")'
_CREATE_A_SECOND_TABLE = (
    'op.create_table("injected_after", sa.Column("id", sa.Integer(), primary_key=True))'
)
_CATCH_AND_CARRY_ON = ("except sa.exc.DBAPIError:", "    pass")
# On SQLite each of these ends the whole transaction, not only the statement
# that failed. On PostgreSQL each is a syntax error, which aborts the
# transaction there.
_INSERT_OR_ROLLBACK = (
    "try:",
    '    op.execute("INSERT OR ROLLBACK INTO injected_table (id) VALUES (1)")',
    *_CATCH_AND_CARRY_ON,
)
_RAISE_ROLLBACK_IN_A_TRIGGER = (
    "try:",
    '    op.execute("CREATE TRIGGER injected_guard BEFORE INSERT ON injected_table'
    " BEGIN SELECT RAISE(ROLLBACK, 'injected'); END\")",
    '    op.execute("INSERT INTO injected_table (id) VALUES (2)")',
    *_CATCH_AND_CARRY_ON,
)
_AN_EMPTY_AUTOCOMMIT_BLOCK = ("with op.get_context().autocommit_block():", "    pass")
# The site is there before the run, so its new name shows if it is kept.
_RENAME_THE_SITE = "UPDATE locations SET name = 'Renamed by the revision'"
_ROLL_THE_CONNECTION_BACK = (
    _CREATE_A_TABLE,
    _INSERT_A_ROW,
    "try:",
    f"    {_INSERT_A_ROW}",
    "except sa.exc.IntegrityError:",
    "    op.get_bind().rollback()",
    f'op.execute("{_RENAME_THE_SITE}")',
)
_A_MAPPED_ROW = (
    "from sqlalchemy.orm import Session, declarative_base",
    _CREATE_A_TABLE,
    _INSERT_A_ROW,
    "class Row(declarative_base()):",
    '    __tablename__ = "injected_table"',
    "    id = sa.Column(sa.Integer, primary_key=True)",
)
_CARRY_ON_AFTER_A_FAILED_FLUSH = (
    *_A_MAPPED_ROW,
    "with Session(op.get_bind()) as session:",
    "    session.add(Row(id=1))",
    "    try:",
    "        session.flush()",
    "    except sa.exc.IntegrityError:",
    "        session.rollback()",
    f'    session.execute(sa.text("{_RENAME_THE_SITE}"))',
    "    session.commit()",
)
# Another connection takes the write lock while the block is open, so Alembic
# cannot begin the transaction that follows it, and the revision carries on.
_LOSE_THE_LOCK_IN_A_BLOCK = (
    "import sqlite3",
    "other = sqlite3.connect(op.get_bind().engine.url.database)",
    "try:",
    "    with op.get_context().autocommit_block():",
    '        other.execute("BEGIN IMMEDIATE")',
    "except sa.exc.OperationalError:",
    "    other.close()",
)
# A second connection asks for the write lock without waiting, and the
# revision fails if it gets it.
_ASK_FOR_THE_WRITE_LOCK = (
    "import sqlite3",
    "other = sqlite3.connect(op.get_bind().engine.url.database, timeout=0)",
    "try:",
    '    other.execute("BEGIN IMMEDIATE")',
    "except sqlite3.OperationalError as error:",
    '    if "database is locked" not in str(error):',
    "        raise",
    "else:",
    '    raise RuntimeError("a second connection got the write lock during the run")',
    "finally:",
    "    other.close()",
)
# Each of these ends the run's transaction and leaves another one open, and
# that one is open is all that SQLAlchemy and the driver can tell. On SQLite it
# takes two statements, so they go to the driver directly, past the check that
# comes before each statement; executescript() commits before it runs a script.
_SWAP_THE_TRANSACTION = {
    "sqlite": {
        "commit": (
            'op.get_bind().connection.driver_connection.execute("COMMIT")',
            'op.get_bind().connection.driver_connection.execute("BEGIN")',
        ),
        "rollback": (
            'op.get_bind().connection.driver_connection.execute("ROLLBACK")',
            'op.get_bind().connection.driver_connection.execute("BEGIN")',
        ),
        "script": ('op.get_bind().connection.driver_connection.executescript("BEGIN")',),
    },
    "postgresql": {
        "commit": ('op.execute("COMMIT AND CHAIN")',),
        "rollback": ('op.execute("ROLLBACK AND CHAIN")',),
        "script": ('op.execute("COMMIT; BEGIN")',),
    },
}


def _scripts_with_a_revision_after_head(tmp_path: Path, statements: tuple[str, ...]) -> Path:
    """A copy of the packaged scripts, ``env.py`` included, plus one revision after head."""
    scripts = tmp_path / "migrations"
    shutil.copytree(SCRIPTS_PATH, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    script = _INJECTED_SCRIPT.format(
        revision=INJECTED_REVISION,
        down_revision=head_revision(),
        body="\n".join(f"    {statement}" for statement in statements),
    )
    (scripts / "versions" / f"{INJECTED_REVISION}.py").write_text(script, encoding="utf-8")
    return scripts


def _injected_config(scripts: Path, url: str) -> Config:
    config = build_alembic_config(url)
    config.set_main_option("script_location", str(scripts))
    return config


def _swap_the_transaction(url: str, way: str) -> tuple[str, ...]:
    return _SWAP_THE_TRANSACTION["sqlite" if url.startswith("sqlite") else "postgresql"][way]


def _table_names(url: str) -> list[str]:
    engine = build_engine(url)
    try:
        return inspect(engine).get_table_names()
    finally:
        engine.dispose()


@dataclass(frozen=True)
class _DatabaseState:
    stamp: str | None
    schema: dict[str, Any]
    triggers: frozenset[str]
    rows: dict[str, int]


def _database_state(url: str) -> _DatabaseState:
    """Stamp, schema, triggers and row counts: everything a failed run must leave alone."""
    engine = build_engine(url)
    try:
        schema = _schema_snapshot(engine)
        trigger_query = (
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"
            if engine.dialect.name == "postgresql"
            else "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        )
        with engine.connect() as connection:
            triggers = frozenset(connection.execute(text(trigger_query)).scalars())
            rows = {
                # Table names come from the inspected schema, never from input.
                table: connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one()  # noqa: S608
                for table in schema
            }
    finally:
        engine.dispose()
    return _DatabaseState(current_revision(url), schema, triggers, rows)


def _seed_a_site(url: str) -> None:
    """One location row whose parent_id is NULL, as every site's is."""
    engine = build_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO locations (id, kind, code, name, parent_id, created_at,"
                    " updated_at) VALUES ('site-a', 'site', 'CAMP-A', 'Campus A', NULL,"
                    " '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
    finally:
        engine.dispose()


def _site_name(url: str) -> str:
    engine = build_engine(url)
    try:
        with engine.connect() as connection:
            return str(connection.execute(text("SELECT name FROM locations")).scalar_one())
    finally:
        engine.dispose()


def _emit_begin(engine: Engine, *, in_autocommit: bool = True) -> Engine:
    """Make the transactions of an SQLite engine real ones; PostgreSQL's already are.

    This is the recipe in SQLAlchemy's SQLite dialect documentation: the
    sqlite3 driver is told to issue no BEGIN of its own, and the engine emits
    BEGIN whenever a transaction starts.
    """
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _leave_transactions_to_sqlalchemy(dbapi_connection: Any, _record: Any) -> None:
            dbapi_connection.isolation_level = None

        @event.listens_for(engine, "begin")
        def _begin(connection: Connection) -> None:
            level = connection.get_execution_options().get("isolation_level")
            if in_autocommit or level != "AUTOCOMMIT":
                connection.exec_driver_sql("BEGIN")

    return engine


def _transactional_engine(url: str) -> Engine:
    """An engine whose transactions are real ones on either database."""
    return _emit_begin(build_engine(url))


def _engine_silent_in_autocommit(url: str) -> Engine:
    """A transactional engine that emits no BEGIN on a connection in AUTOCOMMIT.

    SQLAlchemy's documentation asks that of hooks that emit BEGIN, and the
    migrations' own engine does the same.
    """
    return _emit_begin(build_engine(url), in_autocommit=False)


def _engine_that_begins_in_the_driver(url: str) -> Engine:
    """A transactional engine whose BEGIN does not go through SQLAlchemy."""
    engine = build_engine(url)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "begin")
        def _begin(connection: Connection) -> None:
            connection.connection.driver_connection.execute("BEGIN")

    return engine


def _engine_with_a_statement_before_begin(url: str) -> Engine:
    """A transactional engine that issues a statement of its own before each BEGIN."""
    engine = build_engine(url)

    @event.listens_for(engine, "begin")
    def _select(connection: Connection) -> None:
        connection.exec_driver_sql("SELECT 1")

    return _emit_begin(engine)


def _engine_with_a_statement_on_begin(url: str) -> Engine:
    """A transactional engine that issues a statement of its own in every transaction."""
    engine = _transactional_engine(url)

    @event.listens_for(engine, "begin")
    def _select(connection: Connection) -> None:
        connection.exec_driver_sql("SELECT 1")

    return engine


def _autocommit_false_engine(url: str) -> Engine:
    """An engine whose driver begins transactions by itself, for any statement.

    It is how psycopg works by default, and a mode of sqlite3 from Python 3.12.
    """
    return create_engine(url, connect_args={"autocommit": False})


@pytest.mark.parametrize(
    ("statements", "error", "message"),
    [
        pytest.param(
            (_ADD_A_COLUMN, _CREATE_A_TABLE, _RAISE),
            RuntimeError,
            "injected failure after DDL",
            id="after-ddl",
        ),
        pytest.param(
            (
                _CREATE_A_TABLE,
                'with op.batch_alter_table("locations") as batch_op:',
                '    batch_op.alter_column("parent_id", existing_type=sa.String(36),'
                " nullable=False)",
            ),
            IntegrityError,
            "parent_id",
            id="inside-a-batch-rebuild",
        ),
        pytest.param(
            (_CREATE_A_TABLE, 'op.execute("DELETE FROM alembic_version")'),
            CommandError,
            "expected to match one row",
            id="while-stamping",
        ),
    ],
)
def test_a_failing_revision_leaves_the_schema_where_the_run_started(
    database_url: str,
    tmp_path: Path,
    statements: tuple[str, ...],
    error: type[Exception],
    message: str,
) -> None:
    """A revision that fails takes everything it did with it, and the stamp stays.

    Three places a revision can fail once it has issued DDL: in its own code;
    inside a batch rebuild, which on SQLite creates a copy of the table, fills
    it and swaps it in, refused here by a row the tightened column cannot
    hold; and while the new revision is being recorded, here because the
    revision removed the stamp row that recording updates. Each time the
    database must come out exactly as the run found it: the same tables,
    columns, indexes and constraints, the same triggers, the same number of
    rows in every table and the same stamp. On SQLite the DDL a revision
    issued before its first statement that changed data used to be kept, so
    a second attempt failed on what the first had left behind.
    """
    start = head_revision()
    assert start is not None
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, start)
    _seed_a_site(database_url)
    before = _database_state(database_url)

    with pytest.raises(error, match=message):
        command.upgrade(config, "head")

    after = _database_state(database_url)
    left_behind = sorted(set(after.schema) - set(before.schema))
    assert not left_behind, f"the failed run left tables behind: {left_behind}"
    assert after == before


@pytest.mark.parametrize("handed", [False, True], ids=["own-connection", "handed-connection"])
def test_a_failing_run_rolls_back_every_revision_it_applied(
    database_url: str, tmp_path: Path, handed: bool
) -> None:
    """A run from an empty database that fails at its last revision leaves it empty.

    No stamp and no tables: the revisions that succeeded are undone with the
    one that failed, whether the migrations open their own connection or are
    handed one whose transactions are real. SQLite used to commit after each
    revision even on such a connection, so the database came out stamped at
    the last revision that had succeeded.
    """
    scripts = _scripts_with_a_revision_after_head(
        tmp_path, (_ADD_A_COLUMN, _CREATE_A_TABLE, _RAISE)
    )
    config = _injected_config(scripts, database_url)
    with ExitStack() as stack:
        if handed:
            engine = _transactional_engine(database_url)
            stack.callback(engine.dispose)
            config.attributes["connection"] = stack.enter_context(engine.connect())
        with pytest.raises(RuntimeError, match="injected failure after DDL"):
            command.upgrade(config, "head")

    assert current_revision(database_url) is None
    assert _table_names(database_url) == []


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param(
            (_CREATE_A_TABLE, _INSERT_A_ROW, *_INSERT_OR_ROLLBACK, _CREATE_A_SECOND_TABLE),
            id="insert-or-rollback",
        ),
        pytest.param(
            (_CREATE_A_TABLE, *_RAISE_ROLLBACK_IN_A_TRIGGER, _CREATE_A_SECOND_TABLE),
            id="raise-rollback-in-a-trigger",
        ),
        pytest.param(
            (_CREATE_A_TABLE, _INSERT_A_ROW, *_INSERT_OR_ROLLBACK),
            id="insert-or-rollback-before-the-stamp",
        ),
        pytest.param(
            (_CREATE_A_TABLE, _INSERT_A_ROW, *_INSERT_OR_ROLLBACK, *_AN_EMPTY_AUTOCOMMIT_BLOCK),
            id="insert-or-rollback-before-an-autocommit-block",
        ),
    ],
)
def test_a_run_stops_at_the_first_statement_after_its_transaction_ended(
    database_url: str, tmp_path: Path, statements: tuple[str, ...]
) -> None:
    """A revision that carries on after its transaction ended leaves nothing behind.

    After some errors SQLite rolls back the whole transaction rather than
    the statement: a conflict resolved with ROLLBACK, or RAISE(ROLLBACK) in
    a trigger. A revision that caught such an error and went on used to run
    every later statement outside any transaction, each committed on its
    own, the new stamp included, so the run could even report success with
    the work before the error gone. PostgreSQL refuses every statement after
    an error until the transaction ends, and on SQLite the migration
    environment refuses the next statement itself. Either way the run fails
    at the first statement after the error, whether that is the revision's
    own or the stamp, and the database is exactly as the run found it.
    In one case Alembic's autocommit_block() comes next. It opens with a
    commit, which used to hide that the transaction was gone, so the run
    went on and was stamped without what the revision had done before.
    """
    start = head_revision()
    assert start is not None
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, start)
    _seed_a_site(database_url)
    before = _database_state(database_url)

    error, message = (
        (CommandError, "transaction ended before the run did")
        if database_url.startswith("sqlite")
        else (DBAPIError, "current transaction is aborted")
    )
    with pytest.raises(error, match=message):
        command.upgrade(config, "head")

    assert _database_state(database_url) == before


@pytest.mark.parametrize("handed", [False, True], ids=["own-connection", "autocommit-false"])
def test_a_commit_after_a_lost_transaction_reports_the_loss(tmp_path: Path, handed: bool) -> None:
    """commit() once SQLite has rolled the run back is refused for what came first.

    The refusal of a commit() says that a revision tried to commit part of
    the run. By then there is nothing to commit, so it is the transaction
    that ended which is reported. It is reported in sqlite3's
    ``autocommit=False`` mode too, where the driver cannot roll back without a
    transaction open and says so with an error of its own.
    """
    url = _sqlite_url(tmp_path, "lost.db")
    statements = (
        _CREATE_A_TABLE,
        _INSERT_A_ROW,
        *_INSERT_OR_ROLLBACK,
        "op.get_bind().commit()",
    )
    config = _injected_config(_scripts_with_a_revision_after_head(tmp_path, statements), url)
    with ExitStack() as stack:
        if handed:
            engine = _autocommit_false_engine(url)
            stack.callback(engine.dispose)
            config.attributes["connection"] = stack.enter_context(engine.connect())
        with pytest.raises(CommandError, match="transaction ended before the run did"):
            command.upgrade(config, "head")
    assert _table_names(url) == []


def test_a_revision_that_rolls_back_to_a_savepoint_carries_on(
    database_url: str, tmp_path: Path
) -> None:
    """An error caught inside a savepoint leaves the run's transaction open.

    Only the savepoint is rolled back, so the statements after it run in the
    same transaction and the run commits, on both databases: what stops a
    run is a transaction that has ended, not an error a revision handled.
    """
    statements = (
        _CREATE_A_TABLE,
        _INSERT_A_ROW,
        "try:",
        "    with op.get_bind().begin_nested():",
        f"        {_INSERT_A_ROW}",
        "except sa.exc.IntegrityError:",
        "    pass",
        _CREATE_A_SECOND_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, "head")

    state = _database_state(database_url)
    assert state.stamp == INJECTED_REVISION
    assert state.rows["injected_table"] == 1
    assert "injected_after" in state.schema


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param(("op.get_bind().commit()",), id="connection"),
        pytest.param(
            (
                "from sqlalchemy.orm import Session",
                'session = Session(op.get_bind(), join_transaction_mode="control_fully")',
                'session.execute(sa.text("SELECT 1"))',
                "session.commit()",
            ),
            id="orm-session",
        ),
        pytest.param(
            ("with op.get_context().begin_transaction():", "    pass"), id="begin-transaction"
        ),
        pytest.param(
            (
                "try:",
                "    op.get_bind().commit()",
                "except Exception:",
                "    op.get_bind().connection.driver_connection.commit()",
                "    raise",
            ),
            id="and-then-on-the-driver",
        ),
    ],
)
def test_a_revision_cannot_commit_part_of_a_run(
    database_url: str, tmp_path: Path, statements: tuple[str, ...]
) -> None:
    """A commit() from a revision fails the run before anything of it is kept.

    Whether it comes from the connection, from an ORM session that controls
    the connection's transaction, or from Alembic's begin_transaction() used
    as a context manager, it used to make half the run permanent. SQLAlchemy
    began another transaction for the statements after it, the stamp among
    them, nothing committed that one, and the run reported success. The
    commit is refused before it reaches the database, so the database is
    exactly as the run found it. By then the driver has been rolled back, so
    its own commit() finds nothing to commit either.
    """
    start = head_revision()
    assert start is not None
    scripts = _scripts_with_a_revision_after_head(
        tmp_path, (_CREATE_A_TABLE, *statements, _CREATE_A_SECOND_TABLE)
    )
    config = _injected_config(scripts, database_url)
    command.upgrade(config, start)
    _seed_a_site(database_url)
    before = _database_state(database_url)

    with pytest.raises(CommandError, match="Refusing to commit part of a run"):
        command.upgrade(config, "head")

    assert _database_state(database_url) == before


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param(_ROLL_THE_CONNECTION_BACK, id="connection"),
        pytest.param(_CARRY_ON_AFTER_A_FAILED_FLUSH, id="orm-session"),
        pytest.param(
            (
                _CREATE_A_TABLE,
                "try:",
                "    op.get_bind().commit()",
                "except Exception:",
                "    op.get_bind().rollback()",
                f'op.execute("{_RENAME_THE_SITE}")',
            ),
            id="after-a-refused-commit",
        ),
    ],
)
def test_a_run_stops_once_a_revision_has_rolled_it_back(
    database_url: str, tmp_path: Path, statements: tuple[str, ...]
) -> None:
    """A revision that rolls the run back and carries on fails it, and changes nothing.

    rollback() on the connection undoes the whole run, not only the
    statement that failed, and an ORM session bound to the connection calls
    it by itself when a flush fails. What followed used to run in a
    transaction Alembic knew nothing of: the run reported success with the
    stamp where it was, and a commit() of the session made its part of it
    permanent all the same. Now the next statement is refused, on either
    database, and the row it would have updated keeps its name. That holds
    for a rollback() after a commit() that was refused, too.
    """
    start = head_revision()
    assert start is not None
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, start)
    _seed_a_site(database_url)
    before = _database_state(database_url)

    with pytest.raises(CommandError, match=r"rollback\(\) on the connection"):
        command.upgrade(config, "head")

    assert _database_state(database_url) == before
    assert _site_name(database_url) == "Campus A"


@pytest.mark.parametrize(
    ("statement", "kept"), [("COMMIT", {"injected_table"}), ("ROLLBACK", set())]
)
def test_a_run_stops_once_sql_has_ended_its_transaction(
    database_url: str, tmp_path: Path, statement: str, kept: set[str]
) -> None:
    """COMMIT or ROLLBACK issued as SQL stops the run at its next statement.

    SQLAlchemy does not see the transaction end, but the driver does. What
    ran before a COMMIT is in the database by then and stays there, as the
    refusal says; nothing after it runs, and the stamp does not move.
    """
    start = head_revision()
    assert start is not None
    scripts = _scripts_with_a_revision_after_head(
        tmp_path, (_CREATE_A_TABLE, f'op.execute("{statement}")', _CREATE_A_SECOND_TABLE)
    )
    config = _injected_config(scripts, database_url)
    command.upgrade(config, start)
    before = set(_table_names(database_url))

    with pytest.raises(CommandError, match="transaction ended before the run did"):
        command.upgrade(config, "head")

    assert current_revision(database_url) == start
    assert set(_table_names(database_url)) - before == kept


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param(
            (
                "with Session(op.get_bind()) as session:",
                "    session.add(Row(id=2))",
                "    session.commit()",
            ),
            id="commit",
        ),
        pytest.param(
            (
                "with Session(op.get_bind()) as session:",
                "    try:",
                "        with session.begin_nested():",
                "            session.add(Row(id=1))",
                "    except sa.exc.IntegrityError:",
                "        session.add(Row(id=2))",
                "    session.commit()",
            ),
            id="failed-flush-in-a-savepoint",
        ),
    ],
)
def test_a_revision_may_use_an_orm_session(
    database_url: str, tmp_path: Path, statements: tuple[str, ...]
) -> None:
    """An ORM session bound to the connection works inside the run's transaction.

    Its commit() leaves the transaction to the run, and a flush that fails
    inside begin_nested() undoes only the savepoint, so neither ends the run.
    """
    config = _injected_config(
        _scripts_with_a_revision_after_head(
            tmp_path, (*_A_MAPPED_ROW, *statements, _CREATE_A_SECOND_TABLE)
        ),
        database_url,
    )
    command.upgrade(config, "head")

    state = _database_state(database_url)
    assert state.stamp == INJECTED_REVISION
    assert state.rows["injected_table"] == 2
    assert "injected_after" in state.schema


def test_an_autocommit_block_runs_outside_any_transaction(
    database_url: str, tmp_path: Path
) -> None:
    """A statement no transaction allows runs in Alembic's autocommit_block().

    VACUUM is one on both databases. On SQLite the migrations' engine begins
    each transaction itself, and used to begin one for the block as well.
    """
    statements = (
        _CREATE_A_TABLE,
        "with op.get_context().autocommit_block():",
        '    op.execute("VACUUM")',
        _CREATE_A_SECOND_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, "head")

    assert current_revision(database_url) == INJECTED_REVISION
    assert {"injected_table", "injected_after"} <= set(_table_names(database_url))


@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_a_run_is_held_to_the_transaction_begun_after_an_autocommit_block(
    database_url: str, tmp_path: Path, ending: str
) -> None:
    """A revision cannot end the transaction that follows an autocommit_block() either.

    Not even as its first act after the block, before a statement has run in
    that transaction. What the block did stays, since the block commits it;
    nothing after it does, and the run fails instead of reporting success
    with the stamp where it was.
    """
    start = head_revision()
    assert start is not None
    statements = (
        "with op.get_context().autocommit_block():",
        '    op.execute("CREATE TABLE injected_inside (id INTEGER PRIMARY KEY)")',
        f"op.get_bind().{ending}()",
        _CREATE_A_SECOND_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, start)
    before = set(_table_names(database_url))

    with pytest.raises(CommandError, match="Refusing to"):
        command.upgrade(config, "head")

    assert current_revision(database_url) == start
    assert set(_table_names(database_url)) - before == {"injected_inside"}


@pytest.mark.parametrize("ending", ["commit", "rollback"])
@pytest.mark.parametrize(
    ("build", "then"),
    [
        # The migrations' own engine begins nothing in the block, so here the
        # revision does.
        pytest.param(None, ('op.execute("BEGIN")',), id="own-connection"),
        pytest.param(_transactional_engine, ('op.execute("SELECT 1")',), id="begin-event"),
        pytest.param(_autocommit_false_engine, ('op.execute("SELECT 1")',), id="autocommit-false"),
        # A second block may take the connection out of AUTOCOMMIT before
        # Alembic fails on its way out of the first.
        pytest.param(
            _transactional_engine,
            (*_AN_EMPTY_AUTOCOMMIT_BLOCK, 'op.execute("SELECT 1")'),
            id="begin-event-and-another-block",
        ),
    ],
)
def test_a_run_stops_once_a_revision_has_ended_the_transaction_of_a_block(
    database_url: str,
    tmp_path: Path,
    build: Callable[[str], Engine] | None,
    then: tuple[str, ...],
    ending: str,
) -> None:
    """A revision that ends an autocommit_block()'s own transaction and carries on fails.

    Alembic counts a transaction for the block too. Once a revision has ended
    it, Alembic fails on its way out of the block and begins none for the
    statements that follow. A revision that swallowed that error used to go on
    in the one that SQLAlchemy had begun for the block's next statement, which
    Alembic does not commit, so the run reported success with the stamp where
    it was. Now the run is held to nothing, and stops at its next statement. A
    caller that handed the connection over can go on using it.
    """
    start = head_revision()
    assert start is not None
    statements = (
        "try:",
        "    with op.get_context().autocommit_block():",
        f"        op.get_bind().{ending}()",
        *(f"        {line}" for line in then),
        "except sa.exc.InvalidRequestError:",
        "    pass",
        _CREATE_A_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, start)
    before = _database_state(database_url)

    with ExitStack() as stack:
        connection = None
        if build is not None:
            engine = build(database_url)
            stack.callback(engine.dispose)
            connection = stack.enter_context(engine.connect())
            config.attributes["connection"] = connection
        with pytest.raises(CommandError, match="the run's transaction has ended"):
            command.upgrade(config, "head")
        if connection is not None:
            connection.execute(_CALLERS_LATER_WORK)
            connection.rollback()

    assert _database_state(database_url) == before


def test_a_block_refused_inside_another_leaves_the_outer_one_open(
    database_url: str, tmp_path: Path
) -> None:
    """Alembic refuses an autocommit_block() inside another, and the outer one goes on.

    A revision that catches the refusal can still run in the outer block what
    no transaction allows, and what follows it is one transaction again.
    """
    statements = (
        "with op.get_context().autocommit_block():",
        "    try:",
        "        with op.get_context().autocommit_block():",
        "            pass",
        "    except AssertionError:",
        "        pass",
        '    op.execute("VACUUM")',
        _CREATE_A_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, "head")

    assert current_revision(database_url) == INJECTED_REVISION
    assert "injected_table" in _table_names(database_url)


def test_a_block_that_cannot_commit_what_came_before_it_says_why(tmp_path: Path) -> None:
    """The error of the commit that opens an autocommit_block() is the one that surfaces.

    SQLite refuses that commit while another connection reads. The run has no
    transaction to be held to after that, and its failure is still the lock.
    """
    url = _sqlite_url(tmp_path, "block-behind-a-reader.db")
    start = head_revision()
    assert start is not None
    statements = (
        "import sqlite3",
        _CREATE_A_TABLE,
        "reader = sqlite3.connect(op.get_bind().engine.url.database)",
        'reader.execute("BEGIN")',
        'reader.execute("SELECT name FROM sqlite_master").fetchall()',
        "try:",
        *(f"    {line}" for line in _AN_EMPTY_AUTOCOMMIT_BLOCK),
        "finally:",
        "    reader.close()",
    )
    scripts = _scripts_with_a_revision_after_head(tmp_path, statements)
    config = _injected_config(scripts, f"{url}?timeout=0")
    command.upgrade(config, start)
    before = _database_state(url)

    with pytest.raises(OperationalError, match="database is locked"):
        command.upgrade(config, "head")

    assert _database_state(url) == before


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param((_CREATE_A_TABLE,), id="ddl"),
        pytest.param(('op.execute("BEGIN")', _CREATE_A_TABLE), id="ddl-after-its-own-begin"),
    ],
)
def test_a_run_left_without_a_transaction_after_a_block_fails(
    tmp_path: Path, statements: tuple[str, ...]
) -> None:
    """A run that could not begin again after an autocommit_block() fails.

    Another connection takes the write lock while the block is open, and the
    revision swallows the error that follows. SQLAlchemy then begins no
    transaction for the statements after it, and SQLite would commit each of
    them as it ran, so they are refused. So is a BEGIN that the revision
    issues itself, which would get them through, into a transaction nothing
    commits.
    """
    url = _sqlite_url(tmp_path, "lost-lock.db")
    start = head_revision()
    assert start is not None
    scripts = _scripts_with_a_revision_after_head(
        tmp_path, (*_LOSE_THE_LOCK_IN_A_BLOCK, *statements)
    )
    config = _injected_config(scripts, f"{url}?timeout=0")
    command.upgrade(config, start)

    with pytest.raises(CommandError, match="the run's transaction has ended"):
        command.upgrade(config, "head")

    assert current_revision(url) == start
    assert "injected_table" not in _table_names(url)


def test_an_autocommit_block_still_commits_part_of_a_run(tmp_path: Path) -> None:
    """Alembic's autocommit_block() is allowed to end the run's transaction.

    It commits what the run did before the block, runs the block's statements
    outside any transaction, and begins a new one after it. None of that is
    refused, and the statements after the block run in the new transaction.
    """
    url = _sqlite_url(tmp_path, "autocommit-block.db")
    statements = (
        _CREATE_A_TABLE,
        "with op.get_context().autocommit_block():",
        '    op.execute("CREATE TABLE injected_inside (id INTEGER PRIMARY KEY)")',
        _CREATE_A_SECOND_TABLE,
    )
    config = _injected_config(_scripts_with_a_revision_after_head(tmp_path, statements), url)
    command.upgrade(config, "head")

    assert current_revision(url) == INJECTED_REVISION
    assert {"injected_table", "injected_inside", "injected_after"} <= set(_table_names(url))


@pytest.mark.parametrize(
    ("way", "kept"),
    [
        pytest.param("commit", {"injected_table"}, id="commit"),
        pytest.param("rollback", set(), id="rollback"),
        pytest.param("script", {"injected_table"}, id="script"),
    ],
)
def test_a_run_that_ends_in_another_transaction_is_refused(
    database_url: str, tmp_path: Path, way: str, kept: set[str]
) -> None:
    """A run that is no longer in the transaction it started in is not committed.

    On PostgreSQL, COMMIT AND CHAIN ends a transaction and begins another at
    once, and so does "COMMIT; BEGIN" sent as one string. On SQLite the
    driver's own connection can do the same. SQLAlchemy still counts its
    transaction as open and the driver has one, so such a run used to report
    success and move the stamp, whatever had become of the work before. Now
    the database is asked for the savepoint that the run set at its start,
    which ended with the transaction. What a COMMIT kept stays, and the rest is
    rolled back with the stamp.
    """
    start = head_revision()
    assert start is not None
    statements = (
        _CREATE_A_TABLE,
        *_swap_the_transaction(database_url, way),
        _CREATE_A_SECOND_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    command.upgrade(config, start)
    before = set(_table_names(database_url))

    with pytest.raises(CommandError, match="the savepoint that the run set at its start is gone"):
        command.upgrade(config, "head")

    assert current_revision(database_url) == start
    assert set(_table_names(database_url)) - before == kept


@pytest.mark.parametrize("place", ["before", "after"])
def test_an_autocommit_block_does_not_hide_that_a_run_left_its_transaction(
    database_url: str, tmp_path: Path, place: str
) -> None:
    """A run is refused for a transaction swapped before an autocommit_block(), or after it.

    The commit that opens the block would commit whatever transaction is open,
    so the run is refused before it: the second table, created after the swap,
    is not kept. After the block the run is in another transaction, with a
    savepoint of its own.
    """
    start = head_revision()
    assert start is not None
    swapped = (*_swap_the_transaction(database_url, "commit"), _CREATE_A_SECOND_TABLE)
    config = _injected_config(
        _scripts_with_a_revision_after_head(
            tmp_path,
            (_CREATE_A_TABLE, *swapped, *_AN_EMPTY_AUTOCOMMIT_BLOCK)
            if place == "before"
            else (_CREATE_A_TABLE, *_AN_EMPTY_AUTOCOMMIT_BLOCK, *swapped),
        ),
        database_url,
    )
    command.upgrade(config, start)
    before = set(_table_names(database_url))

    with pytest.raises(CommandError, match="the savepoint that the run set at its start is gone"):
        command.upgrade(config, "head")

    assert current_revision(database_url) == start
    assert set(_table_names(database_url)) - before == {"injected_table"}


@pytest.mark.parametrize(
    ("ending", "kept"),
    [
        pytest.param("op.get_bind().connection.commit()", {"injected_table"}, id="commit"),
        pytest.param("op.get_bind().connection.rollback()", set(), id="rollback"),
        pytest.param(
            "sa.inspect(op.get_bind().engine).get_table_names()", set(), id="shared-connection"
        ),
    ],
)
def test_a_driver_that_begins_again_by_itself_does_not_hide_a_lost_transaction(
    tmp_path: Path, ending: str, kept: set[str]
) -> None:
    """In sqlite3's ``autocommit=False`` mode a transaction is open whatever has happened.

    The driver begins the next one as soon as one ends. That is after its own
    commit() or rollback(), and also after a second SQLAlchemy connection that
    shares the driver's has been given back to the pool, which rolls it back,
    as inspecting the engine does here. A run over such a connection used to
    report success without the work that came before.
    """
    url = _sqlite_url(tmp_path, "begins-again.db")
    start = head_revision()
    assert start is not None
    scripts = _scripts_with_a_revision_after_head(
        tmp_path, (_CREATE_A_TABLE, ending, _CREATE_A_SECOND_TABLE)
    )
    config = _injected_config(scripts, url)
    command.upgrade(config, start)
    before = set(_table_names(url))
    engine = create_engine(url, connect_args={"autocommit": False}, poolclass=StaticPool)
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            with pytest.raises(
                CommandError, match="the savepoint that the run set at its start is gone"
            ):
                command.upgrade(config, "head")
    finally:
        engine.dispose()

    assert current_revision(url) == start
    assert set(_table_names(url)) - before == kept


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param(("op.get_bind().begin_nested()", _INSERT_A_ROW), id="left-open"),
        pytest.param(
            (
                'op.execute("SAVEPOINT injected")',
                _INSERT_A_ROW,
                'op.execute("ROLLBACK TO SAVEPOINT injected")',
                _INSERT_A_ROW,
            ),
            id="as-sql",
        ),
    ],
)
def test_a_revision_may_set_savepoints_of_its_own(
    database_url: str, tmp_path: Path, statements: tuple[str, ...]
) -> None:
    """A revision's own savepoints, left open or issued as SQL, do not get in the run's way."""
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, (_CREATE_A_TABLE, *statements)),
        database_url,
    )
    command.upgrade(config, "head")

    state = _database_state(database_url)
    assert state.stamp == INJECTED_REVISION
    assert state.rows["injected_table"] == 1


def test_a_statement_still_in_progress_is_not_taken_for_a_lost_transaction(
    tmp_path: Path,
) -> None:
    """A result that nobody has read to the end fails the run as what it is.

    SQLite neither releases a savepoint nor commits while an INSERT that
    returns rows is still being read. The run is in its transaction all the
    same, so the error says that a statement is in progress.
    """
    url = _sqlite_url(tmp_path, "in-progress.db")
    start = head_revision()
    assert start is not None
    statements = (
        _CREATE_A_TABLE,
        "op.get_context().unread = op.get_bind().execute(",
        '    sa.text("INSERT INTO injected_table (id) VALUES (1), (2) RETURNING id")',
        ")",
    )
    config = _injected_config(_scripts_with_a_revision_after_head(tmp_path, statements), url)
    command.upgrade(config, start)
    before = _database_state(url)

    with pytest.raises(OperationalError, match="SQL statements in progress"):
        command.upgrade(config, "head")

    assert _database_state(url) == before


@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_a_run_that_ends_inside_an_autocommit_block_is_refused(
    database_url: str, tmp_path: Path
) -> None:
    """A revision that enters an autocommit_block() and never leaves it fails the run.

    The block has committed the run's transaction, and Alembic begins the next
    one on its way out. Statements inside the block are not checked, so it is
    the check at the end of the run that says so. The block is only left when
    it is garbage collected, here at the end, where Alembic's error can go to
    nobody.
    """
    statements = (
        "op.get_context().entered = op.get_context().autocommit_block()",
        "op.get_context().entered.__enter__()",
        _CREATE_A_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    with pytest.raises(CommandError, match="the run's transaction has ended"):
        command.upgrade(config, "head")
    gc.collect()


def test_a_run_that_cannot_set_its_savepoint_after_a_block_stops(tmp_path: Path) -> None:
    """A run without a savepoint in the transaction that follows a block is not let go on.

    SQLite sets no savepoint while an INSERT that returns rows is still being
    read, here one that the block left unread. A revision that swallows that
    error and carries on is stopped at its next statement, so its commit()
    never comes to keep what the statement did.
    """
    url = _sqlite_url(tmp_path, "no-savepoint.db")
    start = head_revision()
    assert start is not None
    statements = (
        _CREATE_A_TABLE,
        "try:",
        "    with op.get_context().autocommit_block():",
        "        unread = op.get_bind().execute(",
        '            sa.text("INSERT INTO injected_table (id) VALUES (1), (2) RETURNING id")',
        "        )",
        "except sa.exc.OperationalError:",
        "    unread.close()",
        _CREATE_A_SECOND_TABLE,
        "op.get_bind().commit()",
    )
    config = _injected_config(_scripts_with_a_revision_after_head(tmp_path, statements), url)
    command.upgrade(config, start)

    with pytest.raises(CommandError, match="the run's transaction has ended"):
        command.upgrade(config, "head")

    assert current_revision(url) == start
    assert "injected_after" not in _table_names(url)


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(command.current, id="current"),
        pytest.param(command.check, id="check"),
        pytest.param(lambda config: command.upgrade(config, "head"), id="upgrade"),
    ],
)
def test_every_command_takes_the_write_lock_before_it_reads(
    tmp_path: Path, run: Callable[[Config], None]
) -> None:
    """Every command that opens an SQLite database takes its write lock before reading it.

    The run begins with BEGIN IMMEDIATE, so while another connection holds
    the lock, a command stops before it reads the stamp, even one that would
    change nothing: current, check, or an upgrade with nothing left to do. A
    plain BEGIN would let each of them read at once, and two upgrades started
    together could both read the same stamp. timeout=0 in the URL makes the
    command stop at once instead of after the driver's five-second wait.
    """
    url = _sqlite_url(tmp_path, "locked.db")
    upgrade_to_head(url)
    other = sqlite3.connect(tmp_path / "locked.db", timeout=0)
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(OperationalError, match="database is locked"):
            run(build_alembic_config(f"{url}?timeout=0"))
    finally:
        other.close()


def test_a_run_holds_the_write_lock_before_its_first_write(tmp_path: Path) -> None:
    """A run keeps SQLite's write lock from its first statement, not from its first write.

    The injected revision is the only one the run applies, and nothing has
    been written when a second connection asks for the write lock from
    inside it, without waiting: the request is refused. A run begun with a
    plain BEGIN would hold only a read lock at that point, and the second
    connection would get the write lock.
    """
    url = _sqlite_url(tmp_path, "held.db")
    start = head_revision()
    assert start is not None
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, _ASK_FOR_THE_WRITE_LOCK), url
    )
    command.upgrade(config, start)

    command.upgrade(config, "head")

    assert current_revision(url) == INJECTED_REVISION


def test_an_sqlite_connection_without_explicit_transactions_is_refused(tmp_path: Path) -> None:
    """A new connection left to the sqlite3 driver's own transaction handling is refused.

    That handling, the driver's default and what the application's engine
    keeps, opens a transaction only before a statement that changes data, so
    DDL issued earlier is committed at once and a failed run could leave it
    behind. The refusal comes before any revision runs.
    """
    url = _sqlite_url(tmp_path, "handed.db")
    engine = build_engine(url)
    try:
        with engine.connect() as connection:
            config = build_alembic_config(url)
            config.attributes["connection"] = connection
            with pytest.raises(CommandError, match="not inside a database transaction"):
                command.upgrade(config, "head")
    finally:
        engine.dispose()
    assert current_revision(url) is None
    assert _table_names(url) == []


def test_a_connection_in_autocommit_is_refused(database_url: str) -> None:
    """A connection in autocommit is refused on either database, before any revision runs.

    Autocommit commits each statement as it runs, whatever the migrations ask
    of the connection. On SQLite, SQLAlchemy's AUTOCOMMIT sets the sqlite3
    connection's isolation_level to None, the value the transaction recipe
    sets too, so what the refusal looks at is whether a transaction is
    actually open.
    """
    engine = build_engine(database_url)
    try:
        with engine.connect() as connection:
            config = build_alembic_config(database_url)
            config.attributes["connection"] = connection.execution_options(
                isolation_level="AUTOCOMMIT"
            )
            with pytest.raises(CommandError, match="not inside a database transaction"):
                command.upgrade(config, "head")
    finally:
        engine.dispose()
    assert current_revision(database_url) is None
    assert _table_names(database_url) == []


def test_a_connection_inside_a_transaction_is_used(database_url: str) -> None:
    """A handed connection whose transactions are real migrates, and the run commits."""
    engine = _transactional_engine(database_url)
    try:
        with engine.connect() as connection:
            config = build_alembic_config(database_url)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()
    assert current_revision(database_url) == head_revision()


def test_an_sqlite_connection_with_autocommit_false_is_used(tmp_path: Path) -> None:
    """sqlite3's ``autocommit=False`` keeps a transaction open, so the connection is used.

    Python 3.12 added that mode for PEP 249 transaction handling. It leaves
    isolation_level at the driver's default, which is why the refusal does
    not go by that attribute.
    """
    url = _sqlite_url(tmp_path, "autocommit-false.db")
    engine = create_engine(url, connect_args={"autocommit": False})
    try:
        with engine.connect() as connection:
            assert connection.connection.driver_connection.isolation_level == ""
            config = build_alembic_config(url)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()
    assert current_revision(url) == head_revision()


def test_an_sqlite_connection_with_autocommit_true_is_refused(tmp_path: Path) -> None:
    """sqlite3's ``autocommit=True`` is refused, even with a transaction open on it.

    In that mode the driver's commit() and rollback() do nothing, so a run
    over such a connection could not end its own transaction. Given an
    engine that emits BEGIN from its 'begin' event, the run used to start
    inside a transaction, report success, and leave nothing behind once the
    connection closed.
    """
    url = _sqlite_url(tmp_path, "autocommit-true.db")
    engine = create_engine(url, connect_args={"autocommit": True})

    @event.listens_for(engine, "begin")
    def _begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN")

    try:
        with engine.connect() as connection:
            config = build_alembic_config(url)
            config.attributes["connection"] = connection
            with pytest.raises(CommandError, match="autocommit=True"):
                command.upgrade(config, "head")
    finally:
        engine.dispose()
    assert current_revision(url) is None
    assert _table_names(url) == []


def test_a_connection_inside_its_callers_transaction_migrates_inside_it(
    database_url: str,
) -> None:
    """A handed connection on which the caller has begun a transaction is used, inside it.

    Alembic leaves a transaction it did not begin to whoever began it, so the
    run is kept only if the caller commits. Here the caller writes a row
    first, which on SQLite is what opens a transaction on a connection from
    build_engine, and rolls back after the run: the stamp it read inside its
    transaction is gone, and so is every table of the chain.
    """
    engine = build_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("CREATE TABLE caller_table (id INTEGER PRIMARY KEY)"))
            connection.execute(text("INSERT INTO caller_table (id) VALUES (1)"))
            config = build_alembic_config(database_url)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            stamp = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
            connection.rollback()
    finally:
        engine.dispose()
    assert stamp == head_revision()
    assert current_revision(database_url) is None
    # On SQLite the caller's CREATE TABLE ran before its transaction began.
    assert set(_table_names(database_url)) <= {"caller_table"}


def test_a_failed_run_leaves_its_callers_transaction_to_the_caller(
    database_url: str, tmp_path: Path
) -> None:
    """A run that fails inside its caller's transaction does not end that transaction.

    The row the caller wrote before the run is still there, and what the run
    did before it failed is pending beside it, the stamp included, so a
    commit would keep both. It is the caller who has to roll back, and once
    it has, nothing of the run remains.
    """
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, (_CREATE_A_TABLE, _RAISE)), database_url
    )
    engine = build_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("CREATE TABLE caller_table (id INTEGER PRIMARY KEY)"))
            connection.execute(text("INSERT INTO caller_table (id) VALUES (1)"))
            config.attributes["connection"] = connection
            with pytest.raises(RuntimeError, match="injected failure after DDL"):
                command.upgrade(config, "head")
            rows = connection.execute(text("SELECT COUNT(*) FROM caller_table")).scalar_one()
            stamp = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
            connection.rollback()
    finally:
        engine.dispose()
    assert (rows, stamp) == (1, head_revision())
    assert current_revision(database_url) is None
    # On SQLite the caller's CREATE TABLE ran before its transaction began.
    assert set(_table_names(database_url)) <= {"caller_table"}


def test_a_run_rolled_back_to_its_callers_savepoint_is_refused(
    database_url: str, tmp_path: Path
) -> None:
    """A revision that rolls back a savepoint its caller had set undoes the run, and fails it.

    The caller's transaction is still the one that is open, but what the run
    had done in it is gone, and its own savepoint with it. The run used to
    report success all the same.
    """
    start = head_revision()
    assert start is not None
    config = _injected_config(
        _scripts_with_a_revision_after_head(
            tmp_path, (_CREATE_A_TABLE, "op.get_bind().get_nested_transaction().rollback()")
        ),
        database_url,
    )
    command.upgrade(config, start)
    engine = _transactional_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.begin()
            connection.begin_nested()
            config.attributes["connection"] = connection
            with pytest.raises(CommandError, match="rolled back to before the run"):
                command.upgrade(config, "head")
            connection.rollback()
    finally:
        engine.dispose()

    assert current_revision(database_url) == start
    assert "injected_table" not in _table_names(database_url)


def test_a_block_after_the_callers_transaction_has_ended_is_refused(
    database_url: str, tmp_path: Path
) -> None:
    """An autocommit_block() is not entered once a revision has ended its caller's transaction.

    Alembic would enter it, since no transaction is open for it to refuse, and
    a revision that swallowed what came of that would then fail for something
    else. It is told that the run's transaction has ended.
    """
    statements = (
        "op.get_bind().rollback()",
        "try:",
        *(f"    {line}" for line in _AN_EMPTY_AUTOCOMMIT_BLOCK),
        "except Exception:",
        "    pass",
        _CREATE_A_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    engine = _autocommit_false_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.begin()
            config.attributes["connection"] = connection
            with pytest.raises(CommandError, match="the run's transaction has ended"):
                command.upgrade(config, "head")
    finally:
        engine.dispose()

    assert _table_names(database_url) == []


def test_a_block_refused_inside_the_callers_transaction_leaves_the_run_as_it_was(
    database_url: str, tmp_path: Path
) -> None:
    """A revision that can do without an autocommit_block() may catch its refusal and go on.

    Alembic refuses the block inside a transaction that it did not begin, with
    an AssertionError, before it has committed anything. The run is still in
    the caller's transaction, and so is a savepoint that the revision set.
    """
    statements = (
        "with op.get_bind().begin_nested():",
        "    try:",
        "        with op.get_context().autocommit_block():",
        '            op.execute("VACUUM")',
        "    except AssertionError:",
        "        pass",
        f"    {_CREATE_A_TABLE}",
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    engine = _transactional_engine(database_url)
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()

    assert current_revision(database_url) == INJECTED_REVISION
    assert "injected_table" in _table_names(database_url)


@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_a_revision_that_ends_its_callers_transaction_leaves_none(
    database_url: str, tmp_path: Path, ending: str
) -> None:
    """A caller whose transaction a revision ended gets its connection back outside one.

    A commit() is refused and a rollback() is not, but either way the
    transaction is over, and the caller's own work in it is undone with the
    run. None is left open on the connection in its place.
    """
    config = _injected_config(
        _scripts_with_a_revision_after_head(
            tmp_path, (f"op.get_bind().{ending}()", _CREATE_A_TABLE)
        ),
        database_url,
    )
    engine = _transactional_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("CREATE TABLE caller_table (id INTEGER PRIMARY KEY)"))
            config.attributes["connection"] = connection
            with pytest.raises(CommandError, match="Refusing to"):
                command.upgrade(config, "head")
            left_open = connection.get_transaction()
    finally:
        engine.dispose()

    assert left_open is None
    assert _table_names(database_url) == []


_CALLERS_LATER_WORK = text("CREATE TABLE callers_later_table (id INTEGER PRIMARY KEY)")


@pytest.mark.parametrize(
    "build",
    [
        _transactional_engine,
        _engine_with_a_statement_on_begin,
        _engine_with_a_statement_before_begin,
        _autocommit_false_engine,
    ],
    ids=["begin-event", "statement-on-begin", "statement-before-begin", "autocommit-false"],
)
@pytest.mark.parametrize(
    ("statements", "message"),
    [
        pytest.param(
            (_CREATE_A_TABLE, "op.get_bind().commit()"),
            "Refusing to commit part of a run",
            id="commit",
        ),
        pytest.param(
            (_CREATE_A_TABLE, "op.get_bind().rollback()"),
            r"rollback\(\) on the connection",
            id="rollback",
        ),
        pytest.param(
            (_CREATE_A_TABLE, _INSERT_A_ROW, *_INSERT_OR_ROLLBACK),
            "transaction ended before the run did|current transaction is aborted",
            id="insert-or-rollback",
        ),
    ],
)
def test_a_handed_connection_keeps_nothing_of_a_failed_run(
    database_url: str,
    tmp_path: Path,
    build: Callable[[str], Engine],
    statements: tuple[str, ...],
    message: str,
) -> None:
    """The caller sees why the run failed and can go on using the connection.

    However the revision ended the run's transaction, the connection comes
    back outside it. What the caller does next is in a transaction of its
    own, undone by a rollback and kept by a commit, and nothing of the run
    is kept with it.
    """
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    engine = build(database_url)
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            with pytest.raises((CommandError, DBAPIError), match=message):
                command.upgrade(config, "head")
            connection.execute(_CALLERS_LATER_WORK)
            connection.rollback()
            connection.execute(_CALLERS_LATER_WORK)
            connection.commit()
    finally:
        engine.dispose()

    assert _table_names(database_url) == ["callers_later_table"]


@pytest.mark.parametrize(
    "build",
    [_transactional_engine, _engine_that_begins_in_the_driver],
    ids=["begin-event", "begin-in-the-driver"],
)
def test_a_handed_connection_keeps_nothing_of_a_transaction_a_revision_began(
    database_url: str, tmp_path: Path, build: Callable[[str], Engine]
) -> None:
    """A transaction that a revision began in place of the run's is not left open either.

    The revision rolls the run back, begins a transaction, tries to commit it,
    swallows the refusal and rolls back. SQLAlchemy sends the driver no
    rollback once a commit() has raised, so the transaction used to stay open
    in the driver, the next BEGIN failed inside it, and the caller could no
    longer roll back what it did next on the connection.
    """
    statements = (
        "op.get_bind().rollback()",
        "op.get_bind().begin()",
        "try:",
        "    op.get_bind().commit()",
        "except Exception:",
        "    op.get_bind().rollback()",
        _CREATE_A_TABLE,
    )
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    engine = build(database_url)
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            with pytest.raises(CommandError, match=r"rollback\(\) on the connection"):
                command.upgrade(config, "head")
            connection.execute(_CALLERS_LATER_WORK)
            connection.rollback()
            connection.execute(_CALLERS_LATER_WORK)
            connection.commit()
    finally:
        engine.dispose()

    assert _table_names(database_url) == ["callers_later_table"]


@pytest.mark.parametrize(
    ("statements", "level"),
    [
        pytest.param(
            ("with op.get_context().autocommit_block():", "    op.get_bind().commit()"),
            None,
            id="commit",
        ),
        pytest.param(
            ("with op.get_context().autocommit_block():", "    op.get_bind().rollback()"),
            None,
            id="rollback",
        ),
        pytest.param(
            (
                "with op.get_bind().begin_nested():",
                *(f"    {line}" for line in _AN_EMPTY_AUTOCOMMIT_BLOCK),
            ),
            None,
            id="block-in-a-savepoint",
        ),
        pytest.param(
            ("with op.get_context().autocommit_block():", "    op.get_bind().commit()"),
            "READ UNCOMMITTED",
            id="with-a-level-of-its-own",
        ),
    ],
)
def test_a_handed_connection_comes_back_out_of_autocommit(
    database_url: str, tmp_path: Path, statements: tuple[str, ...], level: str | None
) -> None:
    """A run that fails in an autocommit_block() does not leave the connection in AUTOCOMMIT.

    Alembic puts it there for the block, and does not take it out again when
    it fails on its way into the block or out of it: once a revision has ended
    the block's own transaction, or with a savepoint open around the block. In
    AUTOCOMMIT the caller's next statement was committed as it ran, and its
    rollback() undid nothing. The isolation level is the caller's again, too.
    """
    config = _injected_config(
        _scripts_with_a_revision_after_head(tmp_path, statements), database_url
    )
    engine = _engine_silent_in_autocommit(database_url)
    try:
        with engine.connect() as connection:
            if level is not None:
                connection.execution_options(isolation_level=level)
            before = connection.get_isolation_level()
            config.attributes["connection"] = connection
            with pytest.raises(InvalidRequestError):
                command.upgrade(config, "head")
            after = connection.get_isolation_level()
            connection.execute(_CALLERS_LATER_WORK)
            connection.rollback()
            undone = "callers_later_table" not in inspect(connection).get_table_names()
            connection.rollback()
            connection.execute(_CALLERS_LATER_WORK)
            connection.commit()
    finally:
        engine.dispose()

    assert undone
    assert after == before
    assert "callers_later_table" in _table_names(database_url)


@pytest.mark.parametrize(
    "build",
    [_transactional_engine, _autocommit_false_engine],
    ids=["begin-event", "autocommit-false"],
)
def test_a_handed_connection_keeps_nothing_of_a_run_whose_commit_failed(
    tmp_path: Path, build: Callable[[str], Engine]
) -> None:
    """A run that fails at its own COMMIT is undone, not left on the connection.

    SQLite refuses a COMMIT while another connection reads, and keeps the
    transaction open for another try. SQLAlchemy counts it as over and sends
    the driver no rollback. The run used to stay on the connection, where
    the caller's next commit kept it or, with an engine that emits BEGIN, the
    caller's next statement failed.
    """
    url = _sqlite_url(tmp_path, "commit-fails.db")
    engine = build(f"{url}?timeout=0")
    reader = sqlite3.connect(tmp_path / "commit-fails.db")
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT name FROM sqlite_master").fetchall()
        with engine.connect() as connection:
            config = build_alembic_config(url)
            config.attributes["connection"] = connection
            with pytest.raises(OperationalError, match="database is locked"):
                command.upgrade(config, "head")
            reader.rollback()
            connection.execute(_CALLERS_LATER_WORK)
            connection.commit()
    finally:
        reader.close()
        engine.dispose()

    assert _table_names(url) == ["callers_later_table"]


@pytest.mark.parametrize(
    "url",
    ["sqlite:///offline.db", "postgresql+psycopg://cfm@localhost/cfm"],
    ids=["sqlite", "postgresql"],
)
def test_an_offline_script_is_one_transaction(url: str) -> None:
    """``upgrade --sql`` prints one BEGIN before the first revision and one COMMIT after the last.

    PostgreSQL scripts always had them. SQLite scripts had none, so each
    statement of an applied script committed on its own. Offline mode
    renders SQL without connecting, so neither case needs a database. The
    script lies between 0002 and 0006, whose data migrations read the tables
    and so cannot be rendered offline.
    """
    buffer = io.StringIO()
    config = Config(output_buffer=buffer)
    config.set_main_option("script_location", str(SCRIPTS_PATH))
    config.attributes["database_url"] = url
    command.upgrade(config, "0002:0005", sql=True)
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    assert lines[0] == "BEGIN;"
    assert lines[-1] == "COMMIT;"
    assert lines.count("BEGIN;") == lines.count("COMMIT;") == 1


def test_the_application_engine_keeps_the_drivers_transaction_handling(tmp_path: Path) -> None:
    """Only the migration run takes transaction control from the sqlite3 driver.

    The migrations build their engine with the function the application uses,
    so whatever they attach must stay on their own engine: after an upgrade
    in the same process, a new application engine still leaves transactions
    to the driver and emits no BEGIN of its own.
    """
    url = _sqlite_url(tmp_path, "application.db")
    upgrade_to_head(url)
    engine = build_engine(url)
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _record(_connection: Connection, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT 1"))
            isolation_level = connection.connection.driver_connection.isolation_level
    finally:
        engine.dispose()
    assert isolation_level == ""
    assert statements == ["SELECT 1"]
