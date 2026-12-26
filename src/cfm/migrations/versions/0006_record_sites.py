"""A site of their own for the records of work.

Until this revision an order, a permit, an incident, a commissioning test or a
punch item followed its asset: whoever could read the asset could read all of
its history, so an asset that moved to another site took that history along.
Each of the five tables now gets a ``site_id`` that is written with the record
and never changes.

The records that exist already are placed from the audit trail, by the rules in
:mod:`cfm.migrations.support.record_sites`. The new append-only table
``site_attributions`` keeps one row for each of them: the site, the rule that
chose it, the audit entries it rests on and what is worth a look. If a record
cannot be placed the revision stops before it changes anything, with a list.

It reads the data, so it cannot be printed as a script with ``--sql``. SQLite
cannot add a NOT NULL column or a foreign key to a table, so there the five
tables are rebuilt. None of them has a trigger to lose, and the append-only
tables are not touched.

A downgrade would discard what this revision worked out and what the
application has recorded since, so it is refused as soon as there is one
record.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError

from cfm.migrations.support.record_sites import ENTITY_TYPES, Result, place_records

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Under Alembic's own logger, whose level alembic.ini sets to INFO.
logger = logging.getLogger("alembic.runtime.migration.record_sites")

RECORD_TABLES = tuple(ENTITY_TYPES)

LISTED = 50
"""How many records a message names. ``site_attributions`` has them all."""


def _need_a_database() -> None:
    if op.get_context().as_sql:
        raise CommandError(
            "Revision 0006 works out from the audit trail which site each record belongs to, "
            "so it needs the database and cannot be printed with --sql."
        )


def _report(result: Result) -> None:
    for (table, method), count in sorted(result.counts().items()):
        logger.info("%s: %d placed by %s", table, count, method)
    for flag, placements in sorted(result.flagged().items()):
        named = ", ".join(f"{p.table} {p.record_id}" for p in placements[:LISTED])
        logger.warning("%s (%d): %s", flag, len(placements), named)
    if result.split:
        logger.warning(
            "linked records on two sites (%d): %s",
            len(result.split),
            "; ".join(result.split[:LISTED]),
        )


def _create_site_attributions() -> None:
    op.create_table(
        "site_attributions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("table_name", sa.String(length=32), nullable=False),
        sa.Column("record_id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=36), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("record_entry_id", sa.Integer(), nullable=True),
        sa.Column("asset_entry_id", sa.Integer(), nullable=True),
        sa.Column("creation_site_id", sa.String(length=36), nullable=True),
        sa.Column("flags", sa.JSON(), nullable=False),
        sa.Column("revision", sa.String(length=16), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("table_name", "record_id", name="uq_site_attributions_record"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE TRIGGER trg_site_attributions_append_only "
            "BEFORE UPDATE OR DELETE OR TRUNCATE ON site_attributions "
            "FOR EACH STATEMENT EXECUTE FUNCTION cfm_append_only()"
        )
        return
    for operation in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER trg_site_attributions_no_{operation.lower()} "
            f"BEFORE {operation} ON site_attributions BEGIN "
            "SELECT RAISE(ABORT, "
            f"'site_attributions is append-only: {operation} is not allowed'); "
            "END"
        )
    op.execute(
        "CREATE TRIGGER trg_site_attributions_no_replace BEFORE INSERT ON site_attributions "
        "WHEN EXISTS (SELECT 1 FROM site_attributions WHERE (id = NEW.id AND NEW.id <> -1)"
        " OR (table_name = NEW.table_name AND record_id = NEW.record_id)) BEGIN "
        "SELECT RAISE(ABORT, 'site_attributions is append-only: "
        "an INSERT colliding with an existing row is not allowed'); "
        "END"
    )


def _store(result: Result) -> None:
    connection = op.get_bind()
    by_table: dict[str, list[dict[str, str]]] = {}
    for placement in result.placements:
        by_table.setdefault(placement.table, []).append(
            {"record": placement.record_id, "site": placement.site_id}
        )
    for name, rows in by_table.items():
        table = sa.table(name, sa.column("id"), sa.column("site_id"))
        connection.execute(
            table.update()
            .where(table.c.id == sa.bindparam("record"))
            .values(site_id=sa.bindparam("site")),
            rows,
        )
    if result.placements:
        now = datetime.now(UTC)
        attributions = sa.table(
            "site_attributions",
            sa.column("table_name", sa.String()),
            sa.column("record_id", sa.String()),
            sa.column("site_id", sa.String()),
            sa.column("method", sa.String()),
            sa.column("record_entry_id", sa.Integer()),
            sa.column("asset_entry_id", sa.Integer()),
            sa.column("creation_site_id", sa.String()),
            sa.column("flags", sa.JSON()),
            sa.column("revision", sa.String()),
            sa.column("recorded_at", sa.DateTime(timezone=True)),
        )
        op.bulk_insert(
            attributions,
            [
                {
                    "table_name": placement.table,
                    "record_id": placement.record_id,
                    "site_id": placement.site_id,
                    "method": placement.method,
                    "record_entry_id": placement.record_entry_id,
                    "asset_entry_id": placement.asset_entry_id,
                    "creation_site_id": placement.creation_site_id,
                    "flags": list(placement.flags),
                    "revision": revision,
                    "recorded_at": now,
                }
                for placement in result.placements
            ],
        )


def upgrade() -> None:
    _need_a_database()
    result = place_records(op.get_bind())
    if result.refused:
        raise CommandError(
            "Refusing to upgrade to 0006: the data names no site for some records "
            f"({len(result.refused)}), and nothing has been changed. See 'Upgrading to 0.3.1' in "
            "docs/admin-guide/13-upgrades.md.\n" + "\n".join(result.refused[:LISTED])
        )
    _create_site_attributions()
    for table in RECORD_TABLES:
        op.add_column(table, sa.Column("site_id", sa.String(length=36), nullable=True))
    _store(result)
    for table in RECORD_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.alter_column("site_id", existing_type=sa.String(length=36), nullable=False)
            batch_op.create_foreign_key(
                f"fk_{table}_site_id", "locations", ["site_id"], ["id"], ondelete="RESTRICT"
            )
            batch_op.create_index(batch_op.f(f"ix_{table}_site_id"), ["site_id"], unique=False)
    _report(result)


def downgrade() -> None:
    _need_a_database()
    connection = op.get_bind()
    kept = sum(
        connection.scalar(sa.select(sa.func.count()).select_from(sa.table(table))) or 0
        for table in RECORD_TABLES
    )
    if kept:
        raise CommandError(
            f"Refusing to downgrade 0006: the site of every record ({kept}) would be lost. "
            "Restore the backup taken before the upgrade instead "
            "(docs/admin-guide/13-upgrades.md)."
        )
    for table in reversed(RECORD_TABLES):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_index(batch_op.f(f"ix_{table}_site_id"))
            batch_op.drop_constraint(f"fk_{table}_site_id", type_="foreignkey")
            batch_op.drop_column("site_id")
    # Its triggers go with it.
    op.drop_table("site_attributions")
