"""Revision 0009 gives the codes of the sites a unique index of their own.

The key that existed covers the parent and the code. A site has no parent, and
nulls are not equal, so it let two sites share a code.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.util import CommandError
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from cfm.database import build_engine
from cfm.migrate import build_alembic_config, current_revision, upgrade_to_head

BEFORE = "0008"
REVISION = "0009"


def _insert(engine: Engine, location_id: str, code: str, parent_id: str | None = None) -> None:
    statement = text(
        "INSERT INTO locations (id, kind, code, name, parent_id, created_at, updated_at)"
        " VALUES (:id, :kind, :code, 'Campus', :parent_id, :now, :now)"
    )
    kind = "site" if parent_id is None else "building"
    values = {"id": location_id, "kind": kind, "code": code, "parent_id": parent_id}
    with engine.begin() as connection:
        connection.execute(statement, {**values, "now": str(datetime.now(UTC))})


@pytest.fixture
def old(database_url: str) -> Iterator[Engine]:
    """A database before the revision, with a site and a building that share a code."""
    command.upgrade(build_alembic_config(database_url), BEFORE)
    engine = build_engine(database_url)
    try:
        _insert(engine, "one", "CAMP-A")
        _insert(engine, "hall", "CAMP-A", parent_id="one")
        yield engine
    finally:
        engine.dispose()


def test_two_sites_with_one_code_stop_the_upgrade(old: Engine, database_url: str) -> None:
    _insert(old, "two", "CAMP-A")
    _insert(old, "three", "CAMP-B")
    with pytest.raises(CommandError, match="Refusing to upgrade to 0009") as refused:
        upgrade_to_head(database_url)
    message = str(refused.value)
    assert message.splitlines()[1:] == ["CAMP-A: one, two"]
    assert "Upgrading from 0.3.1" in message
    assert current_revision(database_url) == BEFORE

    with old.begin() as connection:
        connection.execute(text("UPDATE locations SET code = 'CAMP-C' WHERE id = 'two'"))
    upgrade_to_head(database_url)
    assert current_revision(database_url) == REVISION


def test_from_then_on_the_code_of_a_site_is_unique(old: Engine, database_url: str) -> None:
    upgrade_to_head(database_url)
    with pytest.raises(IntegrityError):
        _insert(old, "two", "CAMP-A")
    _insert(old, "two", "CAMP-B")
    _insert(old, "other-hall", "CAMP-A", parent_id="two")


def test_the_revision_can_be_undone(old: Engine, database_url: str) -> None:
    upgrade_to_head(database_url)
    command.downgrade(build_alembic_config(database_url), BEFORE)
    _insert(old, "two", "CAMP-A")
    assert current_revision(database_url) == BEFORE


@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
def test_the_revision_can_be_printed(dialect: str, capsys: pytest.CaptureFixture[str]) -> None:
    """There is no database to look at then, and the index refuses duplicates by itself."""
    config = build_alembic_config(f"{dialect}://")
    command.upgrade(config, f"{BEFORE}:{REVISION}", sql=True)
    printed = capsys.readouterr().out
    assert "CREATE UNIQUE INDEX uq_locations_site_code ON locations (code)" in printed
    assert "WHERE parent_id IS NULL" in printed
