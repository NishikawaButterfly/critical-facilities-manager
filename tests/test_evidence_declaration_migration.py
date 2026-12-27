"""Revision 0008 gives a declaration to the attachments that were made without one.

Each test writes the rows and the audit entries of release 0.3.0, upgrades, and
reads what every attachment says about its file and where that comes from. The
site, the asset and the records are named by their ids.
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
from httpx import ASGITransport, AsyncClient
from sqlalchemy import MetaData, text

from cfm.database import build_engine
from cfm.migrate import build_alembic_config, current_revision, upgrade_to_head

from .conftest import ACTOR, build_app, create_scoped_user

START = datetime(2026, 1, 1, tzinfo=UTC)
CREATED = {"created_at": START, "updated_at": START}
SHA = "ab" * 32

PREFLIGHT = Path(__file__).resolve().parents[1] / "scripts" / "preflight_upgrade_0_3_1.py"

Declared = tuple[str | None, str | None, str, int | None]


class Release030:
    """A database of release 0.3.0 with one order on each of three sites."""

    def __init__(self, url: str) -> None:
        self.url = url
        command.upgrade(build_alembic_config(url), "0004")
        self.engine = build_engine(url)
        self.tables = MetaData()
        self.tables.reflect(self.engine)
        for site in ("south", "north", "east"):
            self._insert("locations", id=site, kind="site", code=site, name=site, **CREATED)
            self._insert(
                "assets",
                id=f"ups-{site}",
                tag=f"ups-{site}",
                name="UPS",
                asset_type="ups",
                criticality="critical",
                status="operational",
                location_id=site,
                site_id=site,
                **CREATED,
            )
            self._insert(
                "maintenance_orders",
                id=site,
                asset_id=f"ups-{site}",
                order_type="preventive",
                status="scheduled",
                title="Inspection",
                due_date=date(2026, 9, 1),
                **CREATED,
            )

    def _insert(self, table: str, **values: Any) -> Any:
        with self.engine.begin() as connection:
            result = connection.execute(self.tables.tables[table].insert().values(values))
        assert result.inserted_primary_key is not None
        return result.inserted_primary_key[0]

    def stored(self, object_id: str = "scan", sha256: str = SHA) -> None:
        """An object, with what its first uploader declared."""
        self._insert(
            "evidence_objects",
            id=object_id,
            sha256=sha256,
            size_bytes=4,
            filename="first.pdf",
            content_type="application/pdf",
            uploaded_by="first-uploader",
            created_at=START,
        )

    def attached(self, order: str, by: str, minutes: int = 0, object_id: str = "scan") -> int:
        number: int = self._insert(
            "evidence_attachments",
            evidence_object_id=object_id,
            order_id=order,
            attached_by=by,
            attached_at=START + timedelta(minutes=minutes, milliseconds=5),
        )
        return number

    def recorded(self, attachment: int, order: str, **other: Any) -> int:
        """The audit entry of an attachment."""
        after = {
            "attachment_id": attachment,
            "evidence_object_id": "scan",
            "sha256": SHA,
            "size_bytes": 4,
            "filename": f"{order}.jpg",
            "content_type": "image/jpeg",
            "note": None,
            "content_already_stored": False,
        }
        number: int = self._insert(
            "audit_entries",
            occurred_at=START,
            actor="ada",
            entity_type=other.pop("entity_type", "maintenance_order"),
            entity_id=order,
            action="evidence_attached",
            scope=f"site:{order}",
            after=after | other,
        )
        return number

    def upgrade(self, revision: str | None = None) -> None:
        self.engine.dispose()
        if revision is None:
            upgrade_to_head(self.url)
        else:
            command.upgrade(build_alembic_config(self.url), revision)

    def declared(self) -> dict[int, Declared]:
        """What each attachment has now: filename, content type, origin and audit entry."""
        query = (
            "SELECT attachment_id, filename, content_type, origin, source_audit_entry_id"
            " FROM evidence_declarations"
        )
        with self.engine.connect() as connection:
            return {row[0]: tuple(row[1:]) for row in connection.execute(text(query))}


@pytest.fixture
def old(database_url: str) -> Iterator[Release030]:
    database = Release030(database_url)
    try:
        yield database
    finally:
        database.engine.dispose()


def _refused(old: Release030) -> str:
    with pytest.raises(CommandError, match="Refusing to upgrade to 0008") as refused:
        old.upgrade()
    assert current_revision(old.url) == "0004"
    return str(refused.value)


def test_an_attachment_gets_what_its_own_audit_entry_recorded(old: Release030) -> None:
    """Also the first one of the object, whose row says the same."""
    old.stored()
    first = old.attached("south", "first-uploader")
    first_entry = old.recorded(first, "south")
    later = old.attached("north", "ben", minutes=60)
    later_entry = old.recorded(later, "north")
    old.upgrade()
    assert old.declared() == {
        first: ("south.jpg", "image/jpeg", "audit_entry", first_entry),
        later: ("north.jpg", "image/jpeg", "audit_entry", later_entry),
    }


def test_without_an_entry_only_the_first_attachment_gets_what_the_object_says(
    old: Release030, caplog: pytest.LogCaptureFixture
) -> None:
    """The object and its first attachment were written by one request."""
    old.stored()
    first = old.attached("south", "first-uploader")
    later = old.attached("north", "first-uploader")
    with caplog.at_level(logging.INFO, logger="alembic"):
        old.upgrade()
    assert old.declared() == {
        first: ("first.pdf", "application/pdf", "first_ingest", None),
        later: (None, None, "unrecorded", None),
    }
    told = [record.getMessage() for record in caplog.records]
    assert "evidence_attachments: 1 declared by first_ingest" in told
    assert "evidence_attachments: 1 declared by unrecorded" in told


@pytest.mark.parametrize(("by", "minutes"), [("ben", 0), ("first-uploader", 60)])
def test_the_earliest_attachment_left_is_not_taken_for_the_first(
    old: Release030, by: str, minutes: int
) -> None:
    """The first one, on another site, may have been removed at the end of its retention."""
    old.stored()
    left = old.attached("north", by, minutes=minutes)
    old.upgrade()
    assert old.declared() == {left: (None, None, "unrecorded", None)}


@pytest.mark.parametrize(
    "other",
    [
        {"entity_type": "work_permit"},
        {"evidence_object_id": "photo"},
        {"sha256": "cd" * 32},
        {"filename": None},
        {"content_type": ""},
        {"filename": "x" * 256},
    ],
    ids=lambda other: next(iter(other)),
)
def test_an_entry_that_contradicts_its_attachment_stops_the_upgrade(
    old: Release030, other: dict[str, Any]
) -> None:
    old.stored()
    number = old.attached("south", "first-uploader")
    entry = old.recorded(number, "south", **other)
    assert f"evidence_attachments {number}: audit entry {entry} " in _refused(old)


def test_an_entry_on_another_record_stops_the_upgrade(old: Release030) -> None:
    old.stored()
    number = old.attached("south", "first-uploader")
    old.recorded(number, "north")
    assert f"evidence_attachments {number}: " in _refused(old)


def test_an_entry_of_a_removed_attachment_with_the_same_number_is_passed_over(
    old: Release030,
) -> None:
    """SQLite gives the highest number out again after its row is gone."""
    old.stored()
    number = old.attached("south", "ben")
    old.recorded(number, "north")
    old.recorded(number, "south", filename="older.jpg")
    entry = old.recorded(number, "south")
    old.recorded(number + 1, "east")
    old.upgrade()
    assert old.declared() == {number: ("south.jpg", "image/jpeg", "audit_entry", entry)}


@pytest.mark.anyio
async def test_an_attachment_without_a_recorded_declaration_says_so(
    old: Release030, tmp_path: Path
) -> None:
    """The site that reads it is not told what the first uploader declared."""
    old.stored()
    old.attached("south", "first-uploader")
    later = old.attached("north", "ben", minutes=60)
    old.upgrade()
    # The database records a file, so the application wants the store of that file.
    store = tmp_path / "evidence"
    (store / "objects").mkdir(parents=True)
    async with (
        build_app(old.url, evidence_dir=store) as app,
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        _, reader = await create_scoped_user(client, "reader", role="viewer", site_ids=["north"])
        shown = await client.get(f"/api/v1/evidence-attachments/{later}", headers=reader)
        listed = await client.get("/api/v1/maintenance-orders/north/evidence-files", headers=reader)
        metadata = await client.get("/api/v1/evidence-objects/scan", headers=reader)
        everywhere = await client.get("/api/v1/evidence-objects/scan", headers=ACTOR)
    attachment = shown.json()
    assert listed.json() == [attachment]
    assert (attachment["filename"], attachment["content_type"]) == (None, None)
    assert attachment["declaration_origin"] == "unrecorded"
    assert (
        metadata.json()
        == attachment["evidence_object"]
        == {
            "id": "scan",
            "sha256": SHA,
            "size_bytes": 4,
            "filename": f"evidence-{SHA[:12]}",
            "content_type": "application/octet-stream",
            "uploaded_by": "ben",
            "created_at": attachment["attached_at"],
        }
    )
    assert everywhere.json()["filename"] == "first.pdf"
    assert everywhere.json()["uploaded_by"] == "first-uploader"


def test_a_database_with_declarations_cannot_go_back(old: Release030) -> None:
    old.stored()
    old.attached("south", "first-uploader")
    old.upgrade("0008")
    declared = old.declared()
    with pytest.raises(CommandError, match=r"Refusing to downgrade 0008.*\(1\)"):
        command.downgrade(build_alembic_config(old.url), "0007")
    assert current_revision(old.url) == "0008"
    assert old.declared() == declared


def test_a_database_without_attachments_can_go_back(old: Release030) -> None:
    old.upgrade("0008")
    old.engine.dispose()
    command.downgrade(build_alembic_config(old.url), "0007")
    tables = MetaData()
    tables.reflect(old.engine)
    assert "evidence_declarations" not in tables.tables
    old.upgrade("0008")
    assert old.declared() == {}


def _preflight(url: str) -> int:
    status: int = runpy.run_path(str(PREFLIGHT))["main"](["--database-url", url])
    return status


def test_the_preflight_counts_the_declarations_that_the_upgrade_then_makes(
    old: Release030, capsys: pytest.CaptureFixture[str]
) -> None:
    old.stored()
    old.recorded(old.attached("south", "first-uploader"), "south")
    old.attached("north", "ben", minutes=60)
    assert _preflight(old.url) == 0
    told = capsys.readouterr().out.splitlines()
    assert "Evidence attachments, by where their declaration comes from:" in told
    assert "  1 by audit_entry, 1 by unrecorded" in told
    old.upgrade()
    assert sorted(row[2] for row in old.declared().values()) == ["audit_entry", "unrecorded"]


def test_the_preflight_names_the_attachments_that_would_stop_the_upgrade(
    old: Release030, capsys: pytest.CaptureFixture[str]
) -> None:
    old.stored()
    number = old.attached("south", "first-uploader")
    entry = old.recorded(number, "north")
    assert _preflight(old.url) == 1
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith(f"  evidence_attachments {number}: audit entry {entry} ")
    assert last.strip() in _refused(old)
