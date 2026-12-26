"""Show what the upgrade to 0.3.1 would do to a database, and write nothing.

Usage:
    python scripts/preflight_upgrade_0_3_1.py [--database-url URL]

Revision 0006 gives a site to every order, permit, incident, commissioning
test and punch item. This script runs the same rules on a database that has
not been upgraded yet and prints where each record would go: how many by each
rule, which sites would read more or fewer records than today, the records
worth a look, and those in the way. Revision 0008 gives a declaration to every
evidence attachment, and the script counts where each would come from. The
upgrade chapter of the administrator guide explains the words it uses.

The database defaults to ``CFM_DATABASE_URL`` (or the SQLite default) exactly
as the API does. The exit status is 1 if the upgrade would stop, or if there is
nothing here to check.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from cfm.config import get_settings
from cfm.database import build_engine
from cfm.migrate import current_revision
from cfm.migrations.support.evidence_declarations import Result as Declarations
from cfm.migrations.support.evidence_declarations import declare_attachments
from cfm.migrations.support.record_sites import ENTITY_TYPES, Placement, Result, place_records

REVISIONS = ("0002", "0003", "0004", "0005")
"""Where a database can be. 0002 is the first with the columns the rules read."""


class CheckError(Exception):
    """There is no database here that the rules can be run on."""


def read(database_url: str) -> tuple[str, dict[str, str], Result, Declarations]:
    """The revision of the database, the names of its sites and what both revisions would do."""
    url = make_url(database_url)
    if (
        url.get_backend_name() == "sqlite"
        and url.database
        and url.database != ":memory:"
        and not Path(url.database).is_file()
    ):
        # Connecting would create the file.
        raise CheckError(f"there is no database at {url.database}")
    revision = current_revision(database_url)
    if revision not in REVISIONS:
        found = f"at revision {revision}" if revision else "without a revision"
        raise CheckError(
            f"this database is {found}, and this check reads one at {REVISIONS[0]} to "
            f"{REVISIONS[-1]}: releases 0.2.0 and 0.3.0"
        )
    engine = build_engine(database_url)
    try:
        with engine.connect() as connection:
            read_only = (
                "PRAGMA query_only = ON"
                if engine.dialect.name == "sqlite"
                else "SET TRANSACTION READ ONLY"
            )
            connection.execute(sa.text(read_only))
            locations = sa.table("locations", sa.column("id"), sa.column("code"))
            codes = {row.id: row.code for row in connection.execute(sa.select(locations))}
            return revision, codes, place_records(connection), declare_attachments(connection)
    finally:
        engine.dispose()


def report(
    revision: str, codes: dict[str, str], result: Result, declarations: Declarations
) -> Iterator[str]:
    def site(site_id: str | None) -> str:
        if site_id is None:
            return "no site"
        return codes.get(site_id, f"a deleted site ({site_id})")

    def line(placement: Placement) -> str:
        there = site(placement.site_id)
        if placement.site_before != placement.site_id:
            there += f", now read on {site(placement.site_before)}"
        return f"  {placement.table} {placement.record_id}: {there} ({placement.method})"

    yield f"Database at revision {revision}. The upgrade gives a site to these records:"
    counts = result.counts()
    for table in ENTITY_TYPES:
        methods = [
            f"{n} by {method}" for (name, method), n in sorted(counts.items()) if name == table
        ]
        yield f"  {table}: {', '.join(methods) or 'none'}"

    moved = [p for p in result.placements if p.site_before != p.site_id]
    # Nobody holds a grant on a site that is gone.
    more = Counter(p.site_id for p in moved if p.site_id in codes)
    fewer = Counter(p.site_before for p in moved if p.site_before is not None)
    yield ""
    yield "Sites that would read more or fewer records than now:"
    for site_id in sorted(more.keys() | fewer.keys(), key=site):
        yield f"  {site(site_id)}: {more[site_id]} more, {fewer[site_id]} fewer"
    if not more and not fewer:
        yield "  none"

    for flag, placements in sorted(result.flagged().items()):
        yield ""
        yield f"{flag} ({len(placements)}):"
        yield from map(line, placements)
    if result.split:
        yield ""
        yield f"Linked records on two sites ({len(result.split)}):"
        yield from (f"  {pair}" for pair in result.split)

    origins = [f"{n} by {origin}" for origin, n in sorted(declarations.counts().items())]
    yield ""
    yield "Evidence attachments, by where their declaration comes from:"
    yield f"  {', '.join(origins) or 'none'}"

    refused = result.refused + declarations.refused
    yield ""
    if refused:
        yield f"The upgrade would stop at these records ({len(refused)}):"
        yield from (f"  {problem}" for problem in refused)
    else:
        yield "Nothing is in the way of the upgrade."


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Show what the upgrade to 0.3.1 would do to a database, and write nothing."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="SQLAlchemy database URL; defaults to CFM_DATABASE_URL or the SQLite default.",
    )
    database_url = parser.parse_args(arguments).database_url or get_settings().database_url
    try:
        revision, codes, result, declarations = read(database_url)
    except (CheckError, SQLAlchemyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print("\n".join(report(revision, codes, result, declarations)))
    return 1 if result.refused or declarations.refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
