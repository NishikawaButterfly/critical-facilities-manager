"""A declaration of its own for each evidence attachment.

Identical bytes are stored once, and until this revision the filename and the
content type declared for them were too: those of the first upload, which may
have been on another site. The new append-only table ``evidence_declarations``
has one row per attachment, with what its own uploader declared.

The attachments that exist already get theirs from the audit trail, by the rules
in :mod:`cfm.migrations.support.evidence_declarations`. ``origin`` names the
rule. Where nothing was recorded the row says that, and the declaration of the
first upload is not put in its place. If an audit entry contradicts its
attachment the revision stops before it changes anything, with a list.

It reads the data, so it cannot be printed as a script with ``--sql``. No row
that exists already is changed. A downgrade would lose the declarations, so it
is refused as soon as there is one.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import asdict

import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError

from cfm.migrations.support.evidence_declarations import declare_attachments

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Under Alembic's own logger, whose level alembic.ini sets to INFO.
logger = logging.getLogger("alembic.runtime.migration.evidence_declarations")

LISTED = 50
"""How many attachments a message names. The preflight lists them all."""


def _need_a_database() -> None:
    if op.get_context().as_sql:
        raise CommandError(
            "Revision 0008 works out from the audit trail what was declared with each evidence "
            "attachment, so it needs the database and cannot be printed with --sql."
        )


def _create_evidence_declarations() -> sa.Table:
    table = op.create_table(
        "evidence_declarations",
        sa.Column("attachment_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=True),
        sa.Column("content_type", sa.String(length=255), nullable=True),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("source_audit_entry_id", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "origin IN ('attach', 'audit_entry', 'first_ingest', 'unrecorded')",
            name="ck_evidence_declarations_origin",
        ),
        sa.CheckConstraint(
            "(origin = 'unrecorded') = (filename IS NULL)",
            name="ck_evidence_declarations_recorded",
        ),
        sa.CheckConstraint(
            "(filename IS NULL) = (content_type IS NULL)",
            name="ck_evidence_declarations_complete",
        ),
        sa.ForeignKeyConstraint(
            ["attachment_id"], ["evidence_attachments.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("attachment_id"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE TRIGGER trg_evidence_declarations_append_only "
            "BEFORE UPDATE OR DELETE OR TRUNCATE ON evidence_declarations "
            "FOR EACH STATEMENT EXECUTE FUNCTION cfm_append_only()"
        )
        return table
    for operation in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER trg_evidence_declarations_no_{operation.lower()} "
            f"BEFORE {operation} ON evidence_declarations BEGIN "
            "SELECT RAISE(ABORT, "
            f"'evidence_declarations is append-only: {operation} is not allowed'); "
            "END"
        )
    op.execute(
        "CREATE TRIGGER trg_evidence_declarations_no_replace "
        "BEFORE INSERT ON evidence_declarations "
        "WHEN EXISTS (SELECT 1 FROM evidence_declarations"
        " WHERE attachment_id = NEW.attachment_id) BEGIN "
        "SELECT RAISE(ABORT, 'evidence_declarations is append-only: "
        "an INSERT colliding with an existing row is not allowed'); "
        "END"
    )
    return table


def upgrade() -> None:
    _need_a_database()
    result = declare_attachments(op.get_bind())
    if result.refused:
        raise CommandError(
            "Refusing to upgrade to 0008: the audit trail contradicts some evidence attachments "
            f"({len(result.refused)}), and nothing has been changed. See 'Upgrading to 0.3.1' in "
            "docs/admin-guide/13-upgrades.md.\n" + "\n".join(result.refused[:LISTED])
        )
    table = _create_evidence_declarations()
    op.bulk_insert(table, [asdict(declaration) for declaration in result.declarations])
    for origin, count in sorted(result.counts().items()):
        logger.info("evidence_attachments: %d declared by %s", count, origin)


def downgrade() -> None:
    _need_a_database()
    kept = op.get_bind().scalar(
        sa.select(sa.func.count()).select_from(sa.table("evidence_declarations"))
    )
    if kept:
        raise CommandError(
            "Refusing to downgrade 0008: what was declared with each evidence attachment would be "
            f"lost ({kept}). Restore the backup taken before the upgrade instead "
            "(docs/admin-guide/13-upgrades.md)."
        )
    # Its triggers go with it.
    op.drop_table("evidence_declarations")
