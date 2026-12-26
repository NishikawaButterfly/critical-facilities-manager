"""One code for each site.

``uq_locations_parent_code`` covers the parent and the code of a location. A
site has no parent, and nulls are not equal, so that key let two sites share a
code. The service refused the second, but not if both came at the same moment.
This revision adds a unique index on the codes of the locations without a
parent.

If two sites share a code already the revision stops before it changes
anything, with a list. Which of them gets another code is for people to decide.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "uq_locations_site_code"
WITHOUT_PARENT = sa.text("parent_id IS NULL")


def _shared_codes() -> dict[str, list[str]]:
    """The ids of the sites behind each code that more than one of them has."""
    locations = sa.table("locations", sa.column("id"), sa.column("code"), sa.column("parent_id"))
    sites: dict[str, list[str]] = {}
    for code, site_id in op.get_bind().execute(
        sa.select(locations.c.code, locations.c.id)
        .where(locations.c.parent_id.is_(None))
        .order_by(locations.c.code, locations.c.id)
    ):
        sites.setdefault(code, []).append(site_id)
    return {code: ids for code, ids in sites.items() if len(ids) > 1}


def upgrade() -> None:
    # A printed script has no database to look at. There the index itself refuses.
    if not op.get_context().as_sql:
        shared = _shared_codes()
        if shared:
            listed = "\n".join(f"{code}: {', '.join(ids)}" for code, ids in shared.items())
            raise CommandError(
                f"Refusing to upgrade to 0009: some sites share a code ({len(shared)}), and "
                "nothing has been changed. See 'Upgrading from 0.3.1' in "
                f"docs/admin-guide/13-upgrades.md.\n{listed}"
            )
    op.create_index(
        INDEX,
        "locations",
        ["code"],
        unique=True,
        sqlite_where=WITHOUT_PARENT,
        postgresql_where=WITHOUT_PARENT,
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="locations")
