"""Database-level append-only enforcement on audit and evidence tables.

The first four append-only tables (``audit_entries``,
``commissioning_evidence``, ``evidence_attachments``, ``evidence_objects``)
were append-only by convention: the application exposes no update or delete
path for them. A bug, a migration mistake, or anyone holding database
credentials could still rewrite history silently. Migration ``0004`` binds
the invariant to the schema itself with ``BEFORE UPDATE`` / ``BEFORE
DELETE`` triggers that abort the statement.

On SQLite those two triggers leave an insert free to rewrite a row.
``INSERT OR REPLACE`` resolves a key collision by deleting the stored row,
and that deletion fires no delete trigger unless the connection has
``recursive_triggers`` on. The application's connections turn it on, and
migration ``0005`` adds a trigger per table that refuses an insert naming
a stored key, for the connections that do not. PostgreSQL has no
``REPLACE``: its upsert and ``MERGE`` take the update path, which the
statement-level trigger from ``0004`` refuses, and the tests below show
that it does.

``site_attributions`` came with migration ``0006`` and ``evidence_declarations``
with ``0008``, which give them the same triggers.

Triggers are invisible to Alembic autogenerate — the
``test_autogenerate_after_upgrade_head_is_empty`` drift check stays green
precisely because triggers live outside the model metadata it compares.
These tests are the honest replacement for that blindness: they assert the
triggers exist at head and fire on every protected table, so a future
migration that recreates one of these tables (SQLite batch mode drops and
rebuilds the table, silently discarding its triggers) fails CI until it
recreates the triggers too.

These tests follow the session's database: SQLite by default, and the
PostgreSQL server in CI's PostgreSQL job, where they are what proves the
plpgsql trigger actually fires rather than merely that its DDL executed.
The trigger names and the exception class differ between the dialects;
the message an operator would read does not, and neither does the
invariant. The tests that send SQLite's own syntax build their own SQLite
database instead, so they run in every job.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from cfm.database import build_engine
from cfm.migrate import build_alembic_config, upgrade_to_head
from cfm.models import (
    APPEND_ONLY_TABLES,
    Asset,
    AuditEntry,
    CommissioningEvidence,
    CommissioningTest,
    EvidenceAttachment,
    EvidenceDeclaration,
    EvidenceObject,
    Location,
    MaintenanceOrder,
    PunchItem,
    SiteAttribution,
    WorkPermit,
)

# The invariant these tests protect, spelled out rather than imported, so a
# table cannot silently drop out of enforcement by editing the constant.
PROTECTED_TABLES: tuple[str, ...] = (
    "audit_entries",
    "commissioning_evidence",
    "evidence_attachments",
    "evidence_declarations",
    "evidence_objects",
    "site_attributions",
)

KEYS: dict[str, str] = {
    table: "attachment_id" if table == "evidence_declarations" else "id"
    for table in PROTECTED_TABLES
}
"""The primary key of each protected table."""

FORGED_COLUMNS: dict[str, str] = {
    "audit_entries": "actor",
    "commissioning_evidence": "actor",
    "evidence_attachments": "attached_by",
    "evidence_declarations": "filename",
    "evidence_objects": "uploaded_by",
    "site_attributions": "site_id",
}
"""The column of each protected table that an auditor would read first.

It names who wrote the row or, in ``site_attributions``, where the record was
placed and, in ``evidence_declarations``, the file. A forged insert below
rewrites it, so that a replaced row differs from the stored one.
"""

ATTACHMENT_TARGETS: tuple[str, ...] = (
    "commissioning_test_id",
    "punch_item_id",
    "order_id",
    "permit_id",
)
"""The record columns an attachment can hang off, one unique key each."""

COLLIDING_INSERTS = (
    pytest.param("INSERT OR REPLACE", "", id="INSERT OR REPLACE"),
    pytest.param("REPLACE", "", id="REPLACE"),
    pytest.param("INSERT OR IGNORE", "", id="INSERT OR IGNORE"),
    pytest.param("INSERT", " ON CONFLICT DO NOTHING", id="INSERT ON CONFLICT DO NOTHING"),
    pytest.param("INSERT", "", id="INSERT"),
)
"""SQLite's inserts that meet a stored key: a verb, and what follows the rows.

Without a guard the first two delete the stored row, the next two skip the
new one in silence, and the last fails on the key's own constraint, whose
message does not say that the table is append-only.
"""

ROWS_BY_HAND: dict[str, str] = {
    "audit_entries": (
        "(id, occurred_at, actor, entity_type, entity_id, action, resource_scope) VALUES (:rowid,"
        " '2026-01-02 00:00:00', 'mallory', 'asset', 'asset-by-hand', 'updated', 'installation')"
    ),
    "commissioning_evidence": (
        "(id, test_id, note, actor, recorded_at) VALUES (:rowid, 'test-by-hand',"
        " 'Reading by hand.', 'mallory', '2026-01-02 00:00:00')"
    ),
    "evidence_attachments": (
        "(id, evidence_object_id, order_id, attached_by, attached_at) VALUES (:rowid,"
        " 'object-by-hand', 'order-by-hand', 'mallory', '2026-01-02 00:00:00')"
    ),
    "evidence_declarations": (
        "(attachment_id, filename, content_type, origin) VALUES (:rowid, 'by-hand.pdf',"
        " 'application/pdf', 'attach')"
    ),
    "evidence_objects": (
        "(rowid, id, sha256, size_bytes, filename, content_type, uploaded_by, created_at)"
        f" VALUES (:rowid, 'object-by-hand', '{'f' * 64}', 4, 'by-hand.pdf', 'application/pdf',"
        " 'mallory', '2026-01-02 00:00:00')"
    ),
    "site_attributions": (
        "(id, table_name, record_id, site_id, method, flags, revision, recorded_at) VALUES"
        " (:rowid, 'incidents', 'incident-by-hand', 'mallory', 'status_quo', '[]', '0006',"
        " '2026-01-02 00:00:00')"
    ),
}
"""What follows ``INSERT INTO <table>`` for a row under the rowid ``:rowid``.

The rowid is the integer key in every protected table but
``evidence_objects``, whose id is text. No other key of these rows is one
that ``APPLICATION_ROWS`` builds.
"""

APPLICATION_ROWS: dict[str, Callable[[int], Any]] = {
    "audit_entries": lambda n: AuditEntry(
        actor="ben",
        entity_type="asset",
        entity_id=f"asset-{n}",
        action="updated",
        scope="installation",
        resource_scope="installation",
    ),
    "commissioning_evidence": lambda n: CommissioningEvidence(
        test_id="test-1", note=f"Reading {n} nominal.", actor="ben"
    ),
    "evidence_attachments": lambda n: EvidenceAttachment(
        evidence_object_id=f"object-{n}", order_id="order-1", attached_by="ben"
    ),
    "evidence_declarations": lambda n: EvidenceDeclaration(
        attachment_id=n, filename=f"report-{n}.pdf", content_type="application/pdf", origin="attach"
    ),
    "evidence_objects": lambda n: EvidenceObject(
        sha256=str(n) * 64,
        size_bytes=4,
        filename=f"report-{n}.pdf",
        content_type="application/pdf",
        uploaded_by="ben",
    ),
    "site_attributions": lambda n: SiteAttribution(
        table_name="incidents",
        record_id=f"incident-{n}",
        site_id="site-1",
        method="status_quo",
        flags=[],
        revision="0006",
    ),
}
"""The ``n``-th row of each protected table, built as the application builds it.

The models leave the integer id and the rowid to the database, except in
``evidence_declarations``, whose key is the attachment's.
"""

SQLITE_0004_TRIGGERS: frozenset[str] = frozenset(
    f"trg_{table}_no_{operation}"
    for table in PROTECTED_TABLES
    if table not in {"evidence_declarations", "site_attributions"}
    for operation in ("update", "delete")
)
"""The triggers migration 0004 leaves on SQLite: one per operation on each table of its time."""


def _sqlite_url(tmp_path: Path, name: str = "append-only.db") -> str:
    return f"sqlite:///{(tmp_path / name).as_posix()}"


def _migrated_engine(url: str) -> Engine:
    upgrade_to_head(url)
    return build_engine(url)


def _seed_one_row_per_protected_table(engine: Engine) -> None:
    """Insert a minimal object graph so every protected table has one row."""
    with Session(engine) as session:
        site = Location(kind="site", code="CAMP-T", name="Trigger Campus")
        session.add(site)
        session.flush()
        asset = Asset(
            tag="UPS-T-01",
            name="UPS under test",
            asset_type="ups",
            criticality="critical",
            status="installed",
            location_id=site.id,
            site_id=site.id,
        )
        session.add(asset)
        session.flush()
        test = CommissioningTest(
            asset_id=asset.id,
            site_id=site.id,
            title="Load transfer",
            planned_date=datetime.now(UTC).date(),
            status="pending",
        )
        session.add(test)
        session.flush()
        session.add(
            SiteAttribution(
                table_name="commissioning_tests",
                record_id=test.id,
                site_id=site.id,
                method="open_work",
                flags=[],
                revision="0006",
            )
        )
        session.add(CommissioningEvidence(test_id=test.id, note="Reading nominal.", actor="ada"))
        evidence_object = EvidenceObject(
            sha256="0" * 64,
            size_bytes=4,
            filename="report.pdf",
            content_type="application/pdf",
            uploaded_by="ada",
        )
        session.add(evidence_object)
        session.flush()
        attachment = EvidenceAttachment(
            evidence_object_id=evidence_object.id,
            commissioning_test_id=test.id,
            attached_by="ada",
        )
        session.add(attachment)
        session.flush()
        session.add(
            EvidenceDeclaration(
                attachment_id=attachment.id,
                filename="report.pdf",
                content_type="application/pdf",
                origin="attach",
            )
        )
        session.add(
            AuditEntry(
                actor="ada",
                entity_type="asset",
                entity_id=asset.id,
                action="created",
                scope="installation",
                resource_scope=f"site:{site.id}",
                before=None,
                after={"tag": "UPS-T-01"},
            )
        )
        session.commit()


def _attach_the_object_to_every_kind_of_record(engine: Engine) -> None:
    """Attach the seeded object to a punch item, an order and a permit too.

    With the seeded attachment to the test, every target column then holds
    one attachment of the same object.
    """
    with Session(engine) as session:
        asset = session.scalars(select(Asset)).one()
        stored_object = session.scalars(select(EvidenceObject)).one()
        order = MaintenanceOrder(
            order_type="preventive",
            status="draft",
            asset_id=asset.id,
            site_id=asset.site_id,
            title="Quarterly inspection",
            due_date=date(2026, 9, 1),
        )
        punch_item = PunchItem(
            asset_id=asset.id,
            site_id=asset.site_id,
            category="defect",
            severity="major",
            status="open",
            title="Fan guard missing",
        )
        session.add_all([order, punch_item])
        session.flush()
        permit = WorkPermit(
            order_id=order.id,
            site_id=order.site_id,
            scope="Work confined to the unit enclosure.",
            status="requested",
            requested_by="ada",
        )
        session.add(permit)
        session.flush()
        session.add_all(
            [
                EvidenceAttachment(
                    evidence_object_id=stored_object.id,
                    punch_item_id=punch_item.id,
                    attached_by="ada",
                ),
                EvidenceAttachment(
                    evidence_object_id=stored_object.id, order_id=order.id, attached_by="ada"
                ),
                EvidenceAttachment(
                    evidence_object_id=stored_object.id, permit_id=permit.id, attached_by="ada"
                ),
            ]
        )
        session.commit()


@pytest.fixture
def seeded(database_url: str) -> Iterator[Engine]:
    """The session's database at head, one row in every protected table."""
    engine = _migrated_engine(database_url)
    try:
        _seed_one_row_per_protected_table(engine)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def seeded_sqlite(tmp_path: Path) -> Iterator[Engine]:
    """The application's connections to a SQLite database, one row in every protected table."""
    engine = _migrated_engine(_sqlite_url(tmp_path))
    try:
        _seed_one_row_per_protected_table(engine)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def other_client(seeded_sqlite: Engine) -> Iterator[Engine]:
    """Connections to the same database with SQLite's defaults, as a shell or a script opens."""
    engine = create_engine(seeded_sqlite.url)
    try:
        yield engine
    finally:
        engine.dispose()


def _trigger_names(engine: Engine) -> set[str]:
    """Every trigger the connected database carries, whichever dialect it is."""
    query = (
        "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"
        if engine.dialect.name == "postgresql"
        else "SELECT name FROM sqlite_master WHERE type = 'trigger'"
    )
    with engine.connect() as connection:
        return set(connection.execute(text(query)).scalars())


def _expected_trigger_names(engine: Engine) -> set[str]:
    """The trigger names migrations 0004 to 0008 create on this dialect.

    PostgreSQL gets one statement-level trigger per table covering all
    three operations, and nothing for inserts: it has no REPLACE, and its
    upsert and MERGE fire that trigger. SQLite needs one row-level trigger
    per operation because it has no statement-level triggers and no
    TRUNCATE, plus one that refuses an insert colliding with a stored row.
    Both ask a new audit entry for the site it concerns.
    """
    required = {"trg_audit_entries_resource_scope_required"}
    if engine.dialect.name == "postgresql":
        return required | {f"trg_{table}_append_only" for table in PROTECTED_TABLES}
    return required | {
        f"trg_{table}_no_{operation}"
        for table in PROTECTED_TABLES
        for operation in ("update", "delete", "replace")
    }


def _collision_message(table: str) -> str:
    """What the guards of migrations 0005, 0006 and 0008 answer, on every table alike."""
    return f"{table} is append-only: an INSERT colliding with an existing row is not allowed"


def _forged_insert(engine: Engine, table: str, verb: str, clause: str = "") -> str:
    """A ``verb`` that copies every stored row of ``table``, one column rewritten.

    Each copy carries every key of the row it copies, so it collides with
    that row on all of them. ``clause`` follows the copy, for the
    ``ON CONFLICT`` of an upsert.
    """
    quote = engine.dialect.identifier_preparer.quote
    names = [column["name"] for column in inspect(engine).get_columns(table)]
    columns = ", ".join(quote(name) for name in names)
    values = ", ".join(
        "'mallory'" if name == FORGED_COLUMNS[table] else quote(name) for name in names
    )
    # Table and column names come from this file and the schema, never from
    # input. SQLite needs the WHERE to read a following ON CONFLICT as the
    # upsert's rather than as a join constraint.
    return (
        f"{verb} INTO {table} ({columns}) "  # noqa: S608
        f"SELECT {values} FROM {table} WHERE true{clause}"
    )


def _rows(engine: Engine, table: str) -> list[tuple[Any, ...]]:
    with engine.connect() as connection:
        result = connection.execute(text(f"SELECT * FROM {table} ORDER BY {KEYS[table]}"))  # noqa: S608
        return [tuple(row) for row in result]


def _assert_refused_and_intact(
    engine: Engine,
    table: str,
    statement: str,
    message: str,
    parameters: dict[str, Any] | None = None,
) -> None:
    """``statement`` fails with ``message`` and ``table`` keeps every row as it was."""
    stored = _rows(engine, table)
    with engine.begin() as connection, pytest.raises(DatabaseError, match=re.escape(message)):
        connection.execute(text(statement), parameters or {})
    assert _rows(engine, table) == stored


def test_the_models_constant_matches_the_protected_tables() -> None:
    """``APPEND_ONLY_TABLES`` and this file must name the same tables."""
    assert APPEND_ONLY_TABLES == PROTECTED_TABLES


@pytest.mark.parametrize("table", PROTECTED_TABLES)
@pytest.mark.parametrize("operation", ("UPDATE", "DELETE"))
def test_a_direct_mutation_is_blocked(database_url: str, table: str, operation: str) -> None:
    """A raw UPDATE or DELETE aborts with the trigger's message, row intact.

    This runs on whichever database the session is configured for, so the
    PostgreSQL job asserts the plpgsql trigger actually fires rather than
    merely that its DDL executed. Both dialects raise the same message —
    SQLite through ``RAISE(ABORT)``, PostgreSQL through ``RAISE EXCEPTION``
    — under different SQLAlchemy exception classes, so the assertion is on
    their common base and on the text the operator would read.
    """
    # Table names come from this file's own constant, never from input.
    statement = (
        f"UPDATE {table} SET {KEYS[table]} = {KEYS[table]}"  # noqa: S608
        if operation == "UPDATE"
        else f"DELETE FROM {table}"  # noqa: S608
    )
    engine = _migrated_engine(database_url)
    try:
        _seed_one_row_per_protected_table(engine)
        with (
            engine.begin() as connection,
            pytest.raises(DatabaseError, match=f"{table} is append-only"),
        ):
            connection.execute(text(statement))
        with engine.connect() as connection:
            count = connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()  # noqa: S608
        assert count == 1
    finally:
        engine.dispose()


@pytest.mark.parametrize(("verb", "clause"), COLLIDING_INSERTS)
@pytest.mark.parametrize("table", PROTECTED_TABLES)
def test_an_insert_that_meets_a_stored_row_is_refused(
    other_client: Engine, table: str, verb: str, clause: str
) -> None:
    """Whatever the statement would do about the collision, the stored row stays."""
    _assert_refused_and_intact(
        other_client,
        table,
        _forged_insert(other_client, table, verb, clause),
        _collision_message(table),
    )


@pytest.mark.parametrize("table", PROTECTED_TABLES)
def test_replace_fires_the_delete_trigger_on_the_application_connections(
    seeded_sqlite: Engine, table: str
) -> None:
    """On these connections REPLACE deletes no protected row, with or without the insert guard."""
    with seeded_sqlite.begin() as connection:
        connection.execute(text(f"DROP TRIGGER IF EXISTS trg_{table}_no_replace"))
    _assert_refused_and_intact(
        seeded_sqlite,
        table,
        _forged_insert(seeded_sqlite, table, "INSERT OR REPLACE"),
        f"{table} is append-only: DELETE is not allowed",
    )


def test_an_id_that_changes_while_it_is_inserted_replaces_nothing(seeded_sqlite: Engine) -> None:
    """SQLite computes the id of a one-row insert twice: for the guard, and for the stored row.

    ``random()`` can differ between the two. Here a function gives a free id
    the first time and the stored one the second.
    """
    stored = _rows(seeded_sqlite, "audit_entries")
    ids = iter([99, stored[0][0]])
    statement = (
        "INSERT OR REPLACE INTO audit_entries (id, occurred_at, actor, entity_type, entity_id,"
        " action, resource_scope) VALUES (next_id(), '2026-01-01 00:00:00', 'mallory', 'asset',"
        " 'asset-1', 'deleted', 'installation')"
    )
    with seeded_sqlite.connect() as connection:
        connection.connection.driver_connection.create_function("next_id", 0, lambda: next(ids))
        with pytest.raises(DatabaseError, match="audit_entries is append-only: DELETE"):
            connection.execute(text(statement))
    assert _rows(seeded_sqlite, "audit_entries") == stored


@pytest.mark.parametrize(
    ("table", "row"),
    (
        (
            "evidence_attachments",
            "(id, evidence_object_id, order_id, attached_by, attached_at)"
            " SELECT id, 'other-object', 'other-order', 'mallory', attached_at",
        ),
        (
            "evidence_objects",
            "(id, sha256, size_bytes, filename, content_type, uploaded_by, created_at)"
            " SELECT id, 'other-hash', 4, 'forged.pdf', 'text/plain', 'mallory', created_at",
        ),
        (
            "site_attributions",
            "(id, table_name, record_id, site_id, method, flags, revision, recorded_at)"
            " SELECT id, table_name, 'other-record', 'mallory', method, flags, revision,"
            " recorded_at",
        ),
    ),
)
def test_a_stored_id_is_refused_with_no_other_key(
    other_client: Engine, table: str, row: str
) -> None:
    """The other keys that these tables have do not collide here."""
    statement = f"INSERT OR REPLACE INTO {table} {row} FROM {table}"
    _assert_refused_and_intact(other_client, table, statement, _collision_message(table))


def test_the_site_of_a_record_cannot_be_replaced_through_the_record(other_client: Engine) -> None:
    """The record is the second key of its row, and this insert leaves the id to SQLite."""
    statement = (
        "INSERT OR REPLACE INTO site_attributions (table_name, record_id, site_id, method,"
        " flags, revision, recorded_at) SELECT table_name, record_id, 'mallory', method, flags,"
        " revision, recorded_at FROM site_attributions"
    )
    _assert_refused_and_intact(
        other_client, "site_attributions", statement, _collision_message("site_attributions")
    )


def test_evidence_objects_cannot_be_replaced_through_their_hash(other_client: Engine) -> None:
    """A new id cannot take over the content hash of a stored object.

    ``sha256`` is the object's second key. REPLACE resolves a collision on
    it as on the id: the stored object, the row every attachment of those
    bytes points at, is deleted, and the forged row takes its hash.
    """
    statement = (
        "INSERT OR REPLACE INTO evidence_objects (id, sha256, size_bytes, filename,"
        " content_type, uploaded_by, created_at) SELECT 'forged-object', sha256, size_bytes,"
        " 'forged.pdf', content_type, 'mallory', created_at FROM evidence_objects"
    )
    _assert_refused_and_intact(
        other_client, "evidence_objects", statement, _collision_message("evidence_objects")
    )


def test_evidence_objects_cannot_be_replaced_through_their_rowid(other_client: Engine) -> None:
    """The rowid SQLite keeps beside the text id is a key REPLACE honours.

    ``evidence_objects`` is keyed by a text id, so it also has a hidden
    integer rowid, and an insert may name it. A row with a new id and a new
    hash, inserted under a stored object's rowid, replaces that object.
    """
    statement = (
        "INSERT OR REPLACE INTO evidence_objects (rowid, id, sha256, size_bytes, filename,"
        " content_type, uploaded_by, created_at) SELECT rowid, 'forged-object', :forged_hash,"
        " size_bytes, 'forged.pdf', content_type, 'mallory', created_at FROM evidence_objects"
    )
    _assert_refused_and_intact(
        other_client,
        "evidence_objects",
        statement,
        _collision_message("evidence_objects"),
        {"forged_hash": "f" * 64},
    )


@pytest.mark.parametrize("rowid", (-1, -2))
@pytest.mark.parametrize("table", PROTECTED_TABLES)
def test_a_row_under_a_negative_rowid_does_not_block_the_application(
    tmp_path: Path, table: str, rowid: int
) -> None:
    """SQLite shows a trigger -1 for a rowid it has yet to choose, and that is no collision.

    After a row by hand under -2, the next one SQLite numbers is -1.
    """
    engine = _migrated_engine(_sqlite_url(tmp_path))
    try:
        with engine.begin() as connection:
            connection.execute(text(f"INSERT INTO {table} {ROWS_BY_HAND[table]}"), {"rowid": rowid})
        for n in (1, 2, 3):
            with Session(engine) as session:
                session.add(APPLICATION_ROWS[table](n))
                session.commit()
        assert len(_rows(engine, table)) == 4
    finally:
        engine.dispose()


@pytest.mark.parametrize("target", ATTACHMENT_TARGETS)
def test_an_attachment_cannot_be_replaced_through_its_target(
    seeded_sqlite: Engine, other_client: Engine, target: str
) -> None:
    """Each pair of object and record is a key; this insert leaves the id to SQLite."""
    _attach_the_object_to_every_kind_of_record(seeded_sqlite)
    # The target column comes from this file's own constant.
    statement = (
        f"INSERT OR REPLACE INTO evidence_attachments (evidence_object_id, {target},"  # noqa: S608
        f" attached_by, attached_at) SELECT evidence_object_id, {target}, 'mallory',"
        f" attached_at FROM evidence_attachments WHERE {target} IS NOT NULL"
    )
    _assert_refused_and_intact(
        other_client, "evidence_attachments", statement, _collision_message("evidence_attachments")
    )


@pytest.mark.parametrize("table", PROTECTED_TABLES)
def test_an_upsert_cannot_rewrite_a_protected_row(seeded: Engine, table: str) -> None:
    """``INSERT … ON CONFLICT DO UPDATE`` is refused on both dialects, row intact.

    The statement is the same on both. SQLite fires the update trigger for
    the upsert's update, or the insert guard before it where there is one.
    PostgreSQL fires its statement-level update trigger before the
    statement reaches a row, which is the refusal the PostgreSQL job checks
    word for word.
    """
    column = FORGED_COLUMNS[table]
    message = f"{table} is append-only"
    if seeded.dialect.name == "postgresql":
        message += ": UPDATE is not allowed"
    _assert_refused_and_intact(
        seeded,
        table,
        _forged_insert(
            seeded,
            table,
            "INSERT",
            f" ON CONFLICT ({KEYS[table]}) DO UPDATE SET {column} = excluded.{column}",
        ),
        message,
    )


@pytest.mark.parametrize("table", PROTECTED_TABLES)
def test_merge_cannot_rewrite_a_protected_row(database_url: str, table: str) -> None:
    """``MERGE … WHEN MATCHED THEN UPDATE`` is refused by the statement trigger.

    MERGE fires the statement-level triggers of every action it names before
    it reads a row, so the update trigger refuses it whether or not a row
    matches. MERGE needs PostgreSQL 15 or newer; CI runs 16. SQLite has no
    MERGE, so there is nothing to send it there.
    """
    if make_url(database_url).get_backend_name() != "postgresql":
        pytest.skip("MERGE is PostgreSQL syntax; this session's database is SQLite")
    engine = _migrated_engine(database_url)
    try:
        _seed_one_row_per_protected_table(engine)
        # Table and column names come from this file's own constants.
        key = KEYS[table]
        statement = (
            f"MERGE INTO {table} AS stored USING (SELECT {key} FROM {table}) AS forged"  # noqa: S608
            f" ON stored.{key} = forged.{key}"
            f" WHEN MATCHED THEN UPDATE SET {FORGED_COLUMNS[table]} = 'mallory'"
        )
        _assert_refused_and_intact(
            engine, table, statement, f"{table} is append-only: UPDATE is not allowed"
        )
    finally:
        engine.dispose()


def test_ordinary_inserts_still_pass(seeded: Engine) -> None:
    """An insert that collides with nothing goes through, key named or not.

    The application leaves integer ids to the database, generates the text
    ids itself, and looks for a stored hash or attachment before it
    inserts one. What two uploads of the same bytes at once do is in
    ``test_evidence_declarations.py``. The seeded object is attached again to a
    second test and to an order: a NULL target column on either side
    matches nothing, as in the unique constraints the guard mirrors.
    """
    with Session(seeded) as session:
        test = session.scalars(select(CommissioningTest)).one()
        stored_object = session.scalars(select(EvidenceObject)).one()
        second_test = CommissioningTest(
            asset_id=test.asset_id,
            site_id=test.site_id,
            title="Black start",
            planned_date=date(2026, 9, 2),
            status="pending",
        )
        order = MaintenanceOrder(
            order_type="preventive",
            status="draft",
            asset_id=test.asset_id,
            site_id=test.site_id,
            title="Quarterly inspection",
            due_date=date(2026, 9, 1),
        )
        new_object = EvidenceObject(
            sha256="1" * 64,
            size_bytes=4,
            filename="photo.jpg",
            content_type="image/jpeg",
            uploaded_by="ben",
        )
        session.add_all([second_test, order, new_object])
        session.flush()
        session.add_all(
            [
                AuditEntry(
                    actor="ben",
                    entity_type="asset",
                    entity_id=test.asset_id,
                    action="updated",
                    scope="installation",
                    resource_scope="installation",
                    before={"name": "UPS under test"},
                    after={"name": "UPS 1"},
                ),
                CommissioningEvidence(test_id=test.id, note="Second reading nominal.", actor="ben"),
                SiteAttribution(
                    table_name="commissioning_tests",
                    record_id=second_test.id,
                    site_id=test.site_id,
                    method="open_work",
                    flags=[],
                    revision="0006",
                ),
                EvidenceAttachment(
                    evidence_object_id=stored_object.id,
                    commissioning_test_id=second_test.id,
                    attached_by="ben",
                ),
                EvidenceAttachment(
                    evidence_object_id=stored_object.id, order_id=order.id, attached_by="ben"
                ),
                EvidenceAttachment(
                    evidence_object_id=new_object.id,
                    commissioning_test_id=test.id,
                    attached_by="ben",
                ),
            ]
        )
        session.commit()
        session.add(
            EvidenceDeclaration(
                attachment_id=session.scalars(select(func.max(EvidenceAttachment.id))).one(),
                origin="unrecorded",
            )
        )
        session.commit()
    with seeded.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO audit_entries (id, occurred_at, actor, entity_type, entity_id,"
                " action, resource_scope) VALUES (1000, '2026-01-01 00:00:00', 'ben', 'asset',"
                " 'a-1', 'updated', 'installation')"
            )
        )
    with seeded.connect() as connection:
        counts = {
            table: connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()  # noqa: S608
            for table in PROTECTED_TABLES
        }
    assert counts == {
        "audit_entries": 3,
        "commissioning_evidence": 2,
        "evidence_attachments": 4,
        "evidence_declarations": 2,
        "evidence_objects": 2,
        "site_attributions": 2,
    }


def test_triggers_exist_after_upgrade_head(database_url: str) -> None:
    """Every protected table carries all of its append-only triggers at head.

    This presence check is what keeps the autogenerate drift test honest:
    autogenerate cannot see triggers, so a migration that dropped them —
    including a batch table rebuild that discards them as a side effect —
    would pass every schema comparison and fail only here.
    """
    engine = _migrated_engine(database_url)
    try:
        assert _expected_trigger_names(engine) <= _trigger_names(engine)
    finally:
        engine.dispose()


def test_the_number_of_triggers_at_head(database_url: str) -> None:
    """What an operator counts after an upgrade or a restore.

    The administrator guide and the release notes give these numbers.
    """
    engine = _migrated_engine(database_url)
    try:
        if engine.dialect.name == "postgresql":
            assert len(_trigger_names(engine)) == 7
            functions = "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
            with engine.connect() as connection:
                assert set(connection.execute(text(functions)).scalars()) == {
                    "cfm_append_only",
                    "cfm_audit_resource_scope_required",
                }
        else:
            assert len(_trigger_names(engine)) == 19
            guide = (
                Path(__file__).parents[1] / "docs/admin-guide/12-restore-and-disaster-recovery.md"
            )
            assert "# expect 19\n" in guide.read_text(encoding="utf-8")
    finally:
        engine.dispose()


def test_downgrading_below_0005_keeps_the_update_and_delete_triggers(tmp_path: Path) -> None:
    """Below ``0005`` the insert guards are gone and the triggers of ``0004`` remain."""
    url = _sqlite_url(tmp_path, "downgrade-0005.db")
    upgrade_to_head(url)
    command.downgrade(build_alembic_config(url), "0004")
    engine = build_engine(url)
    try:
        assert _trigger_names(engine) == SQLITE_0004_TRIGGERS
    finally:
        engine.dispose()


def test_downgrade_removes_the_triggers_and_the_enforcement(tmp_path: Path) -> None:
    """Downgrading below 0004 returns the tables to convention-only.

    This one builds its own SQLite URL: it asserts on raw literals a
    PostgreSQL server would type differently, and the downgrade path's
    PostgreSQL branch is covered by the migration chain CI runs there.
    """
    url = f"sqlite:///{(tmp_path / 'downgrade.db').as_posix()}"
    upgrade_to_head(url)
    command.downgrade(build_alembic_config(url), "0003")
    engine = build_engine(url)
    try:
        assert not any(name.startswith("trg_") for name in _trigger_names(engine))
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO evidence_objects (id, sha256, size_bytes, filename,"
                    " content_type, uploaded_by, created_at) VALUES ('obj-1', :sha, 4,"
                    " 'report.pdf', 'application/pdf', 'ada', '2026-01-01 00:00:00')"
                ),
                {"sha": "1" * 64},
            )
            connection.execute(text("UPDATE evidence_objects SET filename = 'renamed.pdf'"))
            connection.execute(text("DELETE FROM evidence_objects"))
    finally:
        engine.dispose()
