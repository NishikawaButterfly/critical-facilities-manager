"""Revision 0006 gives a site to the records that were made without one.

Each test writes at revision 0005 the rows and the audit entries that release
0.3.0 wrote, upgrades, and reads where every record went and why. The names of
the sites, assets and records are their ids.
"""

from __future__ import annotations

import logging
import runpy
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.util import CommandError
from sqlalchemy import Connection, MetaData, func, inspect, select, text

from cfm.database import build_engine
from cfm.migrate import build_alembic_config, current_revision, head_revision, upgrade_to_head
from cfm.models import APPEND_ONLY_TABLES

START = datetime(2026, 1, 1, tzinfo=UTC)

ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = ROOT / "scripts" / "preflight_upgrade_0_3_1.py"
UPGRADE_CHAPTER = ROOT / "docs" / "admin-guide" / "13-upgrades.md"

ENTITY_TYPES = {
    "assets": "asset",
    "locations": "location",
    "maintenance_orders": "maintenance_order",
    "work_permits": "work_permit",
    "incidents": "incident",
    "commissioning_tests": "commissioning_test",
    "punch_items": "punch_item",
}

MADE_UP: dict[str, dict[str, Any]] = {
    "locations": {"kind": "site", "name": "Made up"},
    "assets": {
        "name": "UPS",
        "asset_type": "ups",
        "criticality": "critical",
        "status": "operational",
    },
    "maintenance_orders": {
        "asset_id": "ups",
        "order_type": "preventive",
        "status": "done",
        "title": "Inspection",
        "due_date": date(2026, 9, 1),
    },
    "work_permits": {"status": "closed", "scope": "The enclosure.", "requested_by": "ada"},
    "incidents": {"asset_id": "ups", "severity": "high", "status": "resolved", "title": "Tripped"},
    "commissioning_tests": {
        "asset_id": "ups",
        "status": "failed",
        "title": "Load transfer",
        "planned_date": date(2026, 8, 20),
    },
    "punch_items": {
        "category": "defect",
        "severity": "major",
        "status": "closed",
        "title": "Fan guard missing",
    },
}
"""What a row has where a test does not say otherwise."""


class Legacy:
    """A database of release 0.3.0 or an older one, and the upgrade of it."""

    def __init__(self, url: str, revision: str) -> None:
        self.url = url
        command.upgrade(build_alembic_config(url), revision)
        self.engine = build_engine(url)
        self.tables = MetaData()
        self.tables.reflect(self.engine)
        self.minutes = 0

    @property
    def is_sqlite(self) -> bool:
        return self.engine.dialect.name == "sqlite"

    def add(self, table: str, record_id: str, **values: Any) -> None:
        """A row, without a word in the trail."""
        row = {"id": record_id, "created_at": START, "updated_at": START} | MADE_UP[table] | values
        if table == "locations":
            row.setdefault("code", record_id)
        if table == "assets":
            row |= {"tag": record_id, "location_id": row["site_id"]}
        with self.engine.begin() as connection:
            connection.execute(self.tables.tables[table].insert().values(row))

    def wrote(
        self,
        table: str,
        record_id: str,
        action: str,
        scope: str | None = "installation",
        **sites: Any,
    ) -> int:
        """An entry of the trail, two minutes after the one before. Returns its id."""
        self.minutes += sites.pop("minutes", 2)
        moved = {} if not sites else {"site_id": sites["to"]}
        came = {} if sites.get("came") is None else {"site_id": sites["came"]}
        entry = {
            "occurred_at": START + timedelta(minutes=self.minutes),
            "actor": "ada",
            "entity_type": ENTITY_TYPES[table],
            "entity_id": record_id,
            "action": action,
            "scope": scope,
            "before": came or None,
            "after": moved or None,
        }
        with self.engine.begin() as connection:
            result = connection.execute(self.tables.tables["audit_entries"].insert().values(entry))
            assert result.inserted_primary_key is not None
            entry_id: int = result.inserted_primary_key[0]
        return entry_id

    def bought(self, site: str) -> int:
        return self.wrote("assets", "ups", "created", to=site)

    def moved(self, came: str, to: str) -> int:
        return self.wrote("assets", "ups", "updated", came=came, to=to)

    def upgrade(self) -> None:
        self.engine.dispose()
        upgrade_to_head(self.url)

    def attributions(self) -> dict[str, Any]:
        tables = MetaData()
        tables.reflect(self.engine)
        with self.engine.connect() as connection:
            rows = connection.execute(select(tables.tables["site_attributions"])).all()
            for row in rows:
                record = tables.tables[row.table_name]
                stored = select(record.c.site_id).where(record.c.id == row.record_id)
                assert connection.scalar(stored) == row.site_id
        return {row.record_id: row for row in rows}

    def placed(self) -> dict[str, tuple[str, str, list[str]]]:
        """Where each record went, by which rule, and what is worth a look."""
        return {
            record_id: (row.site_id, row.method, row.flags)
            for record_id, row in self.attributions().items()
        }


@pytest.fixture
def legacy(request: pytest.FixtureRequest, database_url: str) -> Iterator[Legacy]:
    """Three sites, and an asset that ended on the last one."""
    database = Legacy(database_url, getattr(request, "param", "0005"))
    try:
        for site in ("south", "north", "east"):
            database.add("locations", site)
        database.add("assets", "ups", site_id="east")
        yield database
    finally:
        database.engine.dispose()


def test_a_record_goes_to_the_site_that_wrote_on_it_last(legacy: Legacy) -> None:
    """From south to north, back to south, and to east, with work done on each."""
    legacy.bought("south")
    legacy.add("maintenance_orders", "serviced")
    legacy.wrote("maintenance_orders", "serviced", "created", "site:south")
    legacy.wrote("maintenance_orders", "serviced", "completed", "site:south")
    to_north = legacy.moved("south", "north")
    legacy.add("incidents", "tripped")
    legacy.wrote("incidents", "tripped", "created")
    resolved = legacy.wrote("incidents", "tripped", "resolved")
    legacy.moved("north", "south")
    legacy.add("maintenance_orders", "started", status="in_progress")
    legacy.wrote("maintenance_orders", "started", "created")
    legacy.add("punch_items", "from-test", asset_id="ups", status="open")
    legacy.add("commissioning_tests", "failed", punch_item_id="from-test")
    legacy.wrote("commissioning_tests", "failed", "created", "site:south")
    legacy.wrote("commissioning_tests", "failed", "result_recorded", "site:south")
    to_east = legacy.moved("south", "east")
    legacy.wrote("punch_items", "from-test", "created", "site:east")
    opened = legacy.wrote("commissioning_tests", "failed", "punch_item_created", "site:east")

    legacy.upgrade()

    assert legacy.placed() == {
        "serviced": ("south", "last_write_authority", []),
        "tripped": ("north", "last_write_timeline", []),
        "started": ("east", "open_work", ["spans_transfer"]),
        "failed": ("east", "last_write_authority", ["spans_transfer"]),
        "from-test": ("east", "open_work", []),
    }
    rows = legacy.attributions()
    assert (rows["tripped"].record_entry_id, rows["tripped"].asset_entry_id) == (resolved, to_north)
    assert (rows["failed"].record_entry_id, rows["failed"].asset_entry_id) == (opened, None)
    assert (rows["started"].asset_entry_id, rows["started"].creation_site_id) == (to_east, "south")
    assert {row.revision for row in rows.values()} == {"0006"}


@pytest.mark.parametrize(
    ("table", "status"),
    [
        ("maintenance_orders", "draft"),
        ("maintenance_orders", "scheduled"),
        ("maintenance_orders", "in_progress"),
        ("incidents", "open"),
        ("incidents", "investigating"),
        ("commissioning_tests", "pending"),
        ("punch_items", "open"),
        ("punch_items", "in_progress"),
    ],
)
def test_unfinished_work_stays_with_its_asset(legacy: Legacy, table: str, status: str) -> None:
    legacy.bought("south")
    legacy.add(table, "record", asset_id="ups", status=status)
    legacy.wrote(table, "record", "created", "site:south")
    legacy.moved("south", "east")
    legacy.upgrade()
    assert legacy.placed() == {"record": ("east", "open_work", ["spans_transfer"])}


@pytest.mark.parametrize(
    ("permit", "order", "site"),
    [
        ("issued", "in_progress", "east"),
        ("issued", "done", "east"),
        ("requested", "scheduled", "east"),
        ("requested", "done", "south"),
        ("closed", "in_progress", "south"),
        ("revoked", "cancelled", "south"),
    ],
)
def test_a_permit_is_unfinished_while_it_allows_work(
    legacy: Legacy, permit: str, order: str, site: str
) -> None:
    legacy.bought("south")
    legacy.add("maintenance_orders", "order", status=order)
    legacy.add("work_permits", "permit", order_id="order", status=permit)
    legacy.wrote("work_permits", "permit", "created", "site:south")
    legacy.moved("south", "east")
    legacy.upgrade()
    assert legacy.placed()["permit"][0] == site


def test_the_grant_named_by_an_entry_outranks_the_trail_of_the_asset(legacy: Legacy) -> None:
    legacy.bought("south")
    legacy.moved("south", "east")
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "resolved", "site:north")
    legacy.upgrade()
    assert legacy.placed() == {"record": ("north", "last_write_authority", ["timeline_disagrees"])}


def test_a_record_without_a_trail_stays_with_its_asset(legacy: Legacy) -> None:
    legacy.bought("south")
    legacy.moved("south", "east")
    legacy.add("incidents", "record")
    legacy.upgrade()
    assert legacy.placed() == {"record": ("east", "status_quo", ["history_unrecorded"])}


@pytest.mark.parametrize(
    "gap", ["no first entry", "a move is missing", "it ends elsewhere", "bought twice"]
)
def test_an_asset_with_gaps_in_its_trail_decides_nothing(legacy: Legacy, gap: str) -> None:
    if gap != "no first entry":
        legacy.bought("south")
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "resolved")
    if gap == "bought twice":
        legacy.bought("south")
    legacy.moved("north" if gap == "a move is missing" else "south", "east")
    if gap == "it ends elsewhere":
        legacy.moved("east", "north")
    legacy.upgrade()
    assert legacy.placed() == {"record": ("east", "status_quo", ["timeline_unverified"])}


@pytest.mark.parametrize(("minutes", "flags"), [(1, ["near_transfer"]), (2, [])])
def test_a_write_within_a_minute_of_a_move_is_marked(
    legacy: Legacy, minutes: int, flags: list[str]
) -> None:
    """PostgreSQL numbers the entries before the writes commit, so the two may have crossed."""
    legacy.bought("south")
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "resolved")
    legacy.wrote("assets", "ups", "updated", came="south", to="east", minutes=minutes)
    legacy.upgrade()
    assert legacy.placed() == {"record": ("south", "last_write_timeline", flags)}


def test_a_write_just_after_the_asset_was_bought_is_not_marked(legacy: Legacy) -> None:
    """There was no other site before, so nothing can have crossed."""
    legacy.bought("south")
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "resolved", minutes=1)
    legacy.moved("south", "east")
    legacy.upgrade()
    assert legacy.placed() == {"record": ("south", "last_write_timeline", [])}


def test_the_site_that_opened_a_record_is_kept_beside_the_one_it_gets(legacy: Legacy) -> None:
    """The grant named by its first entry tells it when the trail of the asset does not."""
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "created", "site:south")
    legacy.wrote("incidents", "record", "resolved", "site:north")
    legacy.upgrade()
    assert legacy.placed() == {"record": ("north", "last_write_authority", ["spans_transfer"])}
    assert legacy.attributions()["record"].creation_site_id == "south"


@pytest.mark.parametrize("scope", ["site:closed", "installation"])
def test_work_of_a_site_that_is_gone_stays_with_the_asset(legacy: Legacy, scope: str) -> None:
    """0.3.0 let a site go once its assets had left it.

    A move a minute after the write says nothing more: the record did not get
    the site that the trail names.
    """
    legacy.bought("closed")
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "resolved", scope)
    legacy.wrote("assets", "ups", "updated", came="closed", to="east", minutes=1)
    legacy.upgrade()
    assert legacy.placed() == {"record": ("east", "status_quo", ["site_deleted"])}


def test_a_punch_item_on_a_location_goes_to_its_site(legacy: Legacy) -> None:
    legacy.add("locations", "building", kind="building", parent_id="north")
    legacy.add("locations", "floor", kind="floor", parent_id="building")
    legacy.add("punch_items", "on-floor", location_id="floor")
    legacy.wrote("punch_items", "on-floor", "created")
    closed = legacy.wrote("punch_items", "on-floor", "closed")
    legacy.add("punch_items", "on-site", location_id="south", status="open")
    legacy.upgrade()
    assert legacy.placed() == {
        "on-floor": ("north", "location_tree", []),
        "on-site": ("south", "location_tree", []),
    }
    row = legacy.attributions()["on-floor"]
    assert (row.record_entry_id, row.asset_entry_id, row.creation_site_id) == (
        closed,
        None,
        "north",
    )


def _location_entry(legacy: Legacy, name: str, kind: str, parent: str | None) -> None:
    """The entry that a deletion left. The row is gone."""
    entry_id = legacy.minutes = legacy.minutes + 1
    with legacy.engine.begin() as connection:
        connection.execute(
            legacy.tables.tables["audit_entries"]
            .insert()
            .values(
                id=1000 + entry_id,
                occurred_at=START,
                actor="ada",
                entity_type="location",
                entity_id=name,
                action="deleted",
                scope="installation",
                before={"id": name, "kind": kind, "parent_id": parent},
            )
        )


def test_a_punch_item_whose_location_is_gone_is_placed_from_the_trail(legacy: Legacy) -> None:
    if not legacy.is_sqlite:
        pytest.skip("PostgreSQL keeps a location that a punch item refers to")
    _location_entry(legacy, "room", "room", "floor")
    _location_entry(legacy, "floor", "floor", "building")
    legacy.add("locations", "building", kind="building", parent_id="north")
    _location_entry(legacy, "shed", "building", "closed")
    _location_entry(legacy, "closed", "site", None)
    legacy.add("punch_items", "on-room", location_id="room")
    legacy.add("punch_items", "on-shed", location_id="shed")
    legacy.upgrade()
    assert legacy.placed() == {
        "on-room": ("north", "location_tree_from_trail", ["location_deleted"]),
        "on-shed": ("closed", "location_tree_from_trail", ["location_deleted", "site_deleted"]),
    }


def _refused(legacy: Legacy) -> str:
    """Upgrade, expect a refusal that leaves the database as it was, and return its text."""
    before = inspect(legacy.engine).get_table_names()
    with pytest.raises(CommandError) as refusal:
        legacy.upgrade()
    assert current_revision(legacy.url) == "0005"
    assert inspect(legacy.engine).get_table_names() == before
    return str(refusal.value)


def test_the_upgrade_stops_at_an_asset_that_is_on_no_site(legacy: Legacy) -> None:
    legacy.add("locations", "building", kind="building", parent_id="north")
    legacy.add("assets", "lost", site_id="building")
    legacy.add("incidents", "fine")
    legacy.add("incidents", "unplaced", asset_id="lost")
    told = _refused(legacy)
    assert "(1)" in told
    assert "incidents unplaced" in told
    assert "fine" not in told


def test_the_upgrade_stops_at_a_location_that_nothing_knows(legacy: Legacy) -> None:
    if not legacy.is_sqlite:
        pytest.skip("PostgreSQL keeps a location that a punch item refers to")
    legacy.add("punch_items", "unplaced", location_id="never-recorded")
    assert "location never-recorded" in _refused(legacy)


def test_the_append_only_tables_stay_as_they_were(legacy: Legacy) -> None:
    legacy.bought("south")
    legacy.moved("south", "east")
    legacy.add("incidents", "record")
    legacy.wrote("incidents", "record", "resolved", "site:south")
    kept = [table for name, table in legacy.tables.tables.items() if name in APPEND_ONLY_TABLES]
    # The other two came later.
    assert len(kept) == len(APPEND_ONLY_TABLES) - 2

    def rows() -> list[Any]:
        with legacy.engine.connect() as connection:
            return [connection.execute(select(table).order_by(table.c.id)).all() for table in kept]

    before = rows()
    legacy.upgrade()
    assert rows() == before


def test_the_upgrade_says_what_it_did(legacy: Legacy, caplog: pytest.LogCaptureFixture) -> None:
    legacy.bought("south")
    legacy.add("maintenance_orders", "corrective")
    legacy.add("incidents", "record", corrective_order_id="corrective")
    legacy.wrote("incidents", "record", "resolved", "site:south")
    legacy.add("work_permits", "permit", order_id="corrective")
    legacy.wrote("work_permits", "permit", "closed", "site:south")
    legacy.add("punch_items", "defect", asset_id="ups")
    legacy.add("commissioning_tests", "failed", punch_item_id="defect")
    legacy.wrote("commissioning_tests", "failed", "punch_item_created", "site:south")
    legacy.moved("south", "east")
    with caplog.at_level(logging.INFO, logger="alembic"):
        legacy.upgrade()
    told = [(record.levelname, record.getMessage()) for record in caplog.records]
    assert ("INFO", "incidents: 1 placed by last_write_authority") in told
    assert (
        "WARNING",
        "history_unrecorded (2): maintenance_orders corrective, punch_items defect",
    ) in told
    assert (
        "WARNING",
        "linked records on two sites (3): "
        "work_permits permit and maintenance_orders corrective; "
        "incidents record and maintenance_orders corrective; "
        "commissioning_tests failed and punch_items defect",
    ) in told


def test_the_statements_of_the_upgrade_chapter_work(legacy: Legacy) -> None:
    legacy.bought("south")
    legacy.add("maintenance_orders", "quiet")
    legacy.add("punch_items", "on-site", location_id="north")
    legacy.upgrade()

    chapter = UPGRADE_CHAPTER.read_text(encoding="utf-8").replace("<id of the site>", "north")
    section = chapter.split("\n## Upgrading to 0.3.1\n")[1].split("\n## ")[0]
    blocks = section.replace("<id of the order>", "quiet").split("```sql\n")[1:]
    counts, flagged, declared, corrected = [
        statement
        for block in blocks
        for statement in block.split("```")[0].split(";")
        if statement.strip()
    ]
    with legacy.engine.begin() as connection:
        assert sorted(tuple(row) for row in connection.execute(text(counts))) == [
            ("maintenance_orders", "status_quo", 1),
            ("punch_items", "location_tree", 1),
        ]
        assert [row.record_id for row in connection.execute(text(flagged))] == ["quiet"]
        assert connection.execute(text(declared)).all() == []
        connection.execute(text(corrected))
        assert connection.scalar(text("SELECT site_id FROM maintenance_orders")) == "north"


def test_a_database_with_records_cannot_go_back(legacy: Legacy) -> None:
    """The sites would be lost, those worked out here and those recorded since."""
    legacy.add("maintenance_orders", "order")
    legacy.add("work_permits", "permit", order_id="order")
    legacy.add("incidents", "incident")
    legacy.add("commissioning_tests", "test")
    legacy.add("punch_items", "item", asset_id="ups")
    legacy.upgrade()
    legacy.engine.dispose()
    with pytest.raises(CommandError, match=r"every record \(5\)"):
        command.downgrade(build_alembic_config(legacy.url), "0005")
    assert legacy.placed().keys() == {"order", "permit", "incident", "test", "item"}


def test_a_database_without_records_can_go_back(legacy: Legacy) -> None:
    legacy.upgrade()
    legacy.engine.dispose()
    command.downgrade(build_alembic_config(legacy.url), "0005")
    after = MetaData()
    after.reflect(legacy.engine)
    assert after.tables.keys() == legacy.tables.tables.keys()
    for name, table in after.tables.items():
        assert table.c.keys() == legacy.tables.tables[name].c.keys()
    with legacy.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(after.tables["assets"])) == 1


def _preflight(url: str, **replaced: Any) -> int:
    """Run the check as its command line does. The names in ``replaced`` take other values."""
    script = runpy.run_path(str(PREFLIGHT))
    script["main"].__globals__.update(replaced)
    status: int = script["main"](["--database-url", url])
    return status


def test_the_preflight_says_what_the_upgrade_then_does(
    legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy.bought("south")
    legacy.add("incidents", "resolved")
    legacy.wrote("incidents", "resolved", "resolved", "site:south")
    legacy.moved("south", "east")
    legacy.add("maintenance_orders", "corrective")
    legacy.add("incidents", "linked", corrective_order_id="corrective")
    legacy.wrote("incidents", "linked", "resolved", "site:south")
    legacy.add("punch_items", "on-site", location_id="north")

    assert _preflight(legacy.url) == 0
    told = capsys.readouterr().out.splitlines()
    assert current_revision(legacy.url) == "0005"
    legacy.upgrade()

    assert told == [
        "Database at revision 0005. The upgrade gives a site to these records:",
        "  maintenance_orders: 1 by status_quo",
        "  work_permits: none",
        "  incidents: 2 by last_write_authority",
        "  commissioning_tests: none",
        "  punch_items: 1 by location_tree",
        "",
        "Sites that would read more or fewer records than now:",
        "  east: 0 more, 2 fewer",
        "  south: 2 more, 0 fewer",
        "",
        "history_unrecorded (1):",
        "  maintenance_orders corrective: east (status_quo)",
        "",
        "timeline_disagrees (1):",
        "  incidents linked: south, now read on east (last_write_authority)",
        "",
        "Linked records on two sites (1):",
        "  incidents linked and maintenance_orders corrective",
        "",
        "Evidence attachments, by where their declaration comes from:",
        "  none",
        "",
        "Nothing is in the way of the upgrade.",
    ]
    assert legacy.placed() == {
        "corrective": ("east", "status_quo", ["history_unrecorded"]),
        "resolved": ("south", "last_write_authority", []),
        "linked": ("south", "last_write_authority", ["timeline_disagrees"]),
        "on-site": ("north", "location_tree", []),
    }


def test_the_preflight_counts_an_item_whose_location_is_gone_as_new_to_its_site(
    legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    """Until now only a grant on every site reached it. A site that is gone reads nothing."""
    if not legacy.is_sqlite:
        pytest.skip("PostgreSQL keeps a location that a punch item refers to")
    _location_entry(legacy, "room", "room", "north")
    _location_entry(legacy, "shed", "building", "closed")
    _location_entry(legacy, "closed", "site", None)
    legacy.add("punch_items", "on-room", location_id="room")
    legacy.add("punch_items", "on-shed", location_id="shed")
    assert _preflight(legacy.url) == 0
    told = capsys.readouterr().out.splitlines()
    assert [line for line in told if "more, " in line] == ["  north: 1 more, 0 fewer"]


@pytest.mark.parametrize("legacy", ["0002", "0003", "0004"], indirect=True)
def test_the_preflight_reads_the_databases_of_older_releases(
    legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    revision = current_revision(legacy.url)
    legacy.add("incidents", "record")
    assert _preflight(legacy.url) == 0
    told = capsys.readouterr().out.splitlines()
    assert told[0].startswith(f"Database at revision {revision}.")
    assert "  incidents: 1 by status_quo" in told
    legacy.upgrade()
    assert legacy.placed() == {"record": ("east", "status_quo", ["history_unrecorded"])}


def test_the_preflight_fails_where_the_upgrade_would_stop(
    legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy.add("locations", "building", kind="building", parent_id="north")
    legacy.add("assets", "lost", site_id="building")
    legacy.add("incidents", "unplaced", asset_id="lost")
    assert _preflight(legacy.url) == 1
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "The upgrade would stop at these records (1):",
        "  incidents unplaced: asset lost is not there, or not on a site",
    ]
    assert "incidents unplaced" in _refused(legacy)


def test_the_preflight_cannot_write(legacy: Legacy, capsys: pytest.CaptureFixture[str]) -> None:
    def write(connection: Connection) -> None:
        connection.execute(text("DELETE FROM assets"))

    assert _preflight(legacy.url, place_records=write) == 1
    assert "read" in capsys.readouterr().err
    with legacy.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(legacy.tables.tables["assets"]))


def test_the_preflight_reads_a_database_that_has_not_been_upgraded(
    tmp_path: Path, legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.db"
    assert _preflight(f"sqlite:///{missing.as_posix()}") == 1
    assert "there is no database at" in capsys.readouterr().err
    assert not missing.exists()

    legacy.upgrade()
    assert _preflight(legacy.url) == 1
    assert f"at revision {head_revision()}" in capsys.readouterr().err
