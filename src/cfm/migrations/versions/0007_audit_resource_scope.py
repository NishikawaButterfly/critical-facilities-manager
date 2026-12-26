"""The site that each audit entry concerns, next to the authority behind it.

``scope`` holds the grant that let a write through. Work done on a site under an
installation-wide grant says ``installation`` there, so it was missing from what
the readers of that site saw. New entries also carry ``resource_scope``, the
site of the record at the moment of the write.

The entries that exist already keep an empty one, which means "not recorded".
Nothing works it out for them: where a record is today does not say where it was
then. This revision writes no row of the table, and its triggers stay as they
are. One more, on both databases, refuses a new entry without the site.

The two indexes serve the filter of a site's readers: by ``resource_scope``, and
by ``scope`` for the older entries alone. The second one stops growing with the
upgrade.

A downgrade would lose the sites recorded since, so it is refused as soon as
there is one. On SQLite it needs release 3.35, the first that can drop a column
without rebuilding the table, which would lose its triggers.

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MESSAGE = "audit_entries requires a resource scope on every new entry"

DROP_COLUMN_SINCE = (3, 35, 0)
"""The SQLite release that brought ``ALTER TABLE ... DROP COLUMN``."""


def upgrade() -> None:
    op.add_column("audit_entries", sa.Column("resource_scope", sa.String(length=64), nullable=True))
    op.create_index("ix_audit_entries_resource_scope_id", "audit_entries", ["resource_scope", "id"])
    op.create_index(
        "ix_audit_entries_legacy_scope_id",
        "audit_entries",
        ["scope", "id"],
        sqlite_where=sa.text("resource_scope IS NULL"),
        postgresql_where=sa.text("resource_scope IS NULL"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute(
            "CREATE FUNCTION cfm_audit_resource_scope_required() RETURNS trigger AS $$ "
            f"BEGIN RAISE EXCEPTION '{MESSAGE}'; END; $$ LANGUAGE plpgsql"
        )
        op.execute(
            "CREATE TRIGGER trg_audit_entries_resource_scope_required "
            "BEFORE INSERT ON audit_entries FOR EACH ROW WHEN (NEW.resource_scope IS NULL) "
            "EXECUTE FUNCTION cfm_audit_resource_scope_required()"
        )
        return
    op.execute(
        "CREATE TRIGGER trg_audit_entries_resource_scope_required "
        "BEFORE INSERT ON audit_entries WHEN NEW.resource_scope IS NULL BEGIN "
        f"SELECT RAISE(ABORT, '{MESSAGE}'); "
        "END"
    )


def downgrade() -> None:
    context = op.get_context()
    if context.as_sql:
        raise CommandError(
            "A downgrade of revision 0007 first looks for entries that it would strip of their "
            "site, so it needs the database and cannot be printed with --sql."
        )
    entries = sa.table("audit_entries", sa.column("resource_scope"))
    recorded = op.get_bind().scalar(
        sa.select(sa.func.count()).select_from(entries).where(entries.c.resource_scope.is_not(None))
    )
    if recorded:
        raise CommandError(
            "Refusing to downgrade 0007: the site that audit entries concern would be lost "
            f"({recorded}). Restore the backup taken before the upgrade instead "
            "(docs/admin-guide/13-upgrades.md)."
        )
    is_sqlite = context.dialect.name == "sqlite"
    if is_sqlite and sqlite3.sqlite_version_info < DROP_COLUMN_SINCE:
        raise CommandError(
            "Refusing to downgrade 0007: dropping a column needs SQLite 3.35 or later, and "
            f"this is {'.'.join(map(str, sqlite3.sqlite_version_info))}. Rebuilding the table "
            "instead would lose its append-only triggers."
        )
    on_table = "" if is_sqlite else " ON audit_entries"
    op.execute(f"DROP TRIGGER trg_audit_entries_resource_scope_required{on_table}")
    if not is_sqlite:
        op.execute("DROP FUNCTION cfm_audit_resource_scope_required()")
    op.drop_index("ix_audit_entries_legacy_scope_id", table_name="audit_entries")
    op.drop_index("ix_audit_entries_resource_scope_id", table_name="audit_entries")
    op.drop_column("audit_entries", "resource_scope")
