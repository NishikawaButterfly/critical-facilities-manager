"""Refuse, on SQLite, an insert that names the key of an append-only row.

Migration ``0004`` refuses ``UPDATE`` and ``DELETE`` on the audit and
evidence tables, which on SQLite left an insert free to rewrite a row:
``INSERT OR REPLACE`` deletes the stored row it collides with, and that
deletion fires the delete trigger only on a connection that has turned
``recursive_triggers`` on. The application's connections do
(:func:`cfm.database.build_engine`), and there ``REPLACE`` deletes nothing.
For every other connection, a script's or a shell's, this migration adds a
``BEFORE INSERT`` trigger per table that refuses an insert naming a key a
stored row holds: the id, the rowid SQLite keeps beside a text id, a
content hash, or a pair of object and record.

The trigger sees the row and not the statement's conflict clause, so
``INSERT OR IGNORE`` and ``ON CONFLICT DO NOTHING`` fail as well, where
they used to skip the row.

SQLite leaves ``NEW.rowid`` undefined in a ``BEFORE INSERT`` trigger while
the rowid is still its own to choose, and shows -1. That names no key, so
the guards leave -1 out; otherwise a row stored by hand under -1 would
block every insert the application makes. Such a row is left to the delete
trigger, and so to ``recursive_triggers``.

On those other connections it is a guard against mistakes and no more. An
id that SQLite computes again for the row it stores, as it does with
``random()``, is not the one the trigger was shown. And whoever can write
the file can drop the triggers, or turn them off for one connection: there
the file's permissions are the boundary.

PostgreSQL gets no DDL. It has no ``REPLACE``, and its upsert and
``MERGE`` fire the statement-level trigger from ``0004``. The tables and
their keys are frozen here on purpose, as in ``0004``.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STORED_KEYS: dict[str, str] = {
    "audit_entries": "id = NEW.id AND NEW.id <> -1",
    "commissioning_evidence": "id = NEW.id AND NEW.id <> -1",
    "evidence_attachments": (
        "(id = NEW.id AND NEW.id <> -1)"
        " OR (evidence_object_id = NEW.evidence_object_id"
        " AND (commissioning_test_id = NEW.commissioning_test_id"
        " OR punch_item_id = NEW.punch_item_id"
        " OR order_id = NEW.order_id"
        " OR permit_id = NEW.permit_id))"
    ),
    "evidence_objects": (
        "id = NEW.id OR sha256 = NEW.sha256 OR (rowid = NEW.rowid AND NEW.rowid <> -1)"
    ),
}
"""Each protected table, and when a stored row holds a key of the incoming one.

``NEW`` is the incoming row, and the bare columns are the stored row's.
NULL equals nothing, so an empty record column of an attachment matches no
stored one, as in the unique constraints.
"""


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        return
    for table, holds_a_key in STORED_KEYS.items():
        # Names and conditions come from the constant above, never from input.
        op.execute(
            f"CREATE TRIGGER trg_{table}_no_replace BEFORE INSERT ON {table} "  # noqa: S608
            f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {holds_a_key}) BEGIN "
            f"SELECT RAISE(ABORT, '{table} is append-only: "
            "an INSERT colliding with an existing row is not allowed'); "
            "END"
        )


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        return
    for table in STORED_KEYS:
        op.execute(f"DROP TRIGGER trg_{table}_no_replace")
