"""Revision 0007 adds the site to new audit entries and leaves the old ones alone.

Each test writes at revision 0006 the entries that release 0.3.0 wrote,
upgrades, and reads them through the API. An old entry has no recorded site and
gets none: a site reader sees it under the authority it carries, as before. The
exception is a move between two sites, which holds both of them. Each side is
shown its own half.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from alembic import command
from alembic.util import CommandError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, Engine, MetaData, func, insert, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from cfm.authz import SiteAccess
from cfm.database import build_engine
from cfm.migrate import build_alembic_config, current_revision, upgrade_to_head
from cfm.models import AuditEntry, SiteGrant, User

from .conftest import ACTOR, build_app, create_scoped_user

pytestmark = pytest.mark.anyio

START = datetime(2026, 1, 1, tzinfo=UTC)

Entry = dict[str, Any]


class Trail:
    """A database at revision 0006 with three sites, and its audit entries."""

    def __init__(self, url: str) -> None:
        self.url = url
        command.upgrade(build_alembic_config(url), "0006")
        self.engine = build_engine(url)
        for site in ("south", "north", "east"):
            self._insert(
                "locations",
                id=site,
                kind="site",
                code=site,
                name=site,
                created_at=START,
                updated_at=START,
            )

    def _insert(self, table: str, **values: Any) -> int | str:
        tables = MetaData()
        tables.reflect(self.engine, only=[table], resolve_fks=False)
        with self.engine.begin() as connection:
            result = connection.execute(tables.tables[table].insert().values(values))
        assert result.inserted_primary_key is not None
        key: int | str = result.inserted_primary_key[0]
        return key

    def wrote(self, action: str, scope: str | None, **values: Any) -> int | str:
        """An entry as release 0.3.0 stored it. Returns its id."""
        entry = {"entity_type": "asset", "entity_id": "ups", "before": None, "after": None}
        return self._insert(
            "audit_entries",
            occurred_at=START,
            actor="ada",
            action=action,
            scope=scope,
            **(entry | values),
        )

    def moved(self, scope: str) -> int | str:
        """The one entry of a move from south to north that also renamed the asset."""
        return self.wrote(
            "updated",
            scope,
            before={"location_id": "south-room", "site_id": "south", "tag": "SOUTH-1"},
            after={"location_id": "north-room", "site_id": "north", "tag": "NORTH-1"},
        )

    def upgrade(self) -> None:
        self.engine.dispose()
        upgrade_to_head(self.url)

    def upgrade_to_0007(self) -> None:
        self.engine.dispose()
        command.upgrade(build_alembic_config(self.url), "0007")

    def rows(self) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            stored = connection.execute(text("SELECT * FROM audit_entries ORDER BY id"))
            return [dict(row) for row in stored.mappings()]

    def triggers(self) -> dict[str, str]:
        sql = (
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
            if self.engine.dialect.name == "sqlite"
            else "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal"
        )
        with self.engine.connect() as connection:
            return {row[0]: row[1] for row in connection.execute(text(sql))}


@pytest.fixture
def trail(database_url: str) -> Iterator[Trail]:
    database = Trail(database_url)
    try:
        yield database
    finally:
        database.engine.dispose()


@asynccontextmanager
async def _served(trail: Trail) -> AsyncIterator[AsyncClient]:
    async with build_app(trail.url) as app:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


async def _shown_to(client: AsyncClient, *sites: str) -> dict[int, Entry]:
    """What a viewer with a grant on each of these sites is shown, by entry id."""
    _, reader = await create_scoped_user(
        client, "-".join(("at", *sites)), role="viewer", site_ids=list(sites)
    )
    return await _entries(client, reader)


async def _entries(client: AsyncClient, headers: dict[str, str]) -> dict[int, Entry]:
    page = await client.get("/api/v1/audit-entries", params={"actor": "ada"}, headers=headers)
    assert page.status_code == 200, page.text
    items = page.json()["items"]
    assert page.json()["total"] == len(items)
    return {entry["id"]: entry for entry in items}


async def test_entries_recorded_before_the_upgrade_keep_the_authority_rule(trail: Trail) -> None:
    """None of them is given a site, and none becomes visible that was not."""
    south = trail.wrote("created", "site:south", after={"site_id": "south"})
    installation = trail.wrote("created", "installation", after={"site_id": "south"})
    unsited = trail.wrote("status_changed", None)
    within = trail.wrote("updated", "site:south", before={"tag": "a"}, after={"tag": "b"})
    before = trail.rows()

    trail.upgrade()

    assert trail.rows() == [{**row, "resource_scope": None} for row in before]
    async with _served(trail) as client:
        assert set(await _shown_to(client, "south")) == {south, within}
        assert await _shown_to(client, "north") == {}
        everything = await _entries(client, ACTOR)
        assert set(everything) == {south, installation, unsited, within}
        assert {entry["resource_scope"] for entry in everything.values()} == {None}


@pytest.mark.parametrize("scope", ["site:north", "installation"])
async def test_a_legacy_cross_site_move_is_shown_to_each_side_with_its_own_half(
    trail: Trail, scope: str
) -> None:
    move = trail.moved(scope)
    stored = trail.rows()
    trail.upgrade()

    async with _served(trail) as client:
        source = (await _shown_to(client, "south"))[int(move)]
        target = (await _shown_to(client, "north"))[int(move)]
        both = (await _shown_to(client, "south", "north"))[int(move)]
        assert await _shown_to(client, "east") == {}

    before = {"location_id": "south-room", "site_id": "south", "tag": "SOUTH-1"}
    after = {"location_id": "north-room", "site_id": "north", "tag": "NORTH-1"}
    assert (source["before"], source["after"]) == (before, None)
    assert (target["before"], target["after"]) == (None, after)
    assert (both["before"], both["after"], both["scope"]) == (before, after, scope)
    assert both["withheld"] == []
    # The scope that 0.3.0 recorded is the destination's.
    names_the_target = scope == "site:north"
    assert source["scope"] == (None if names_the_target else scope)
    assert source["withheld"] == (["after", "scope"] if names_the_target else ["after"])
    assert (target["scope"], target["withheld"]) == (scope, ["before"])
    assert "north" not in str(source).lower()
    assert "south" not in str(target).lower()
    # The rows after it are the accounts of these readers.
    assert trail.rows()[: len(stored)] == [row | {"resource_scope": None} for row in stored]


async def test_a_legacy_deduplication_flag_is_withheld_from_site_readers(trail: Trail) -> None:
    recorded = {"filename": "report.pdf", "sha256": "0" * 64}
    attached = trail.wrote(
        "evidence_attached",
        "site:south",
        entity_type="maintenance_order",
        after={**recorded, "content_already_stored": True},
    )
    trail.upgrade()

    async with _served(trail) as client:
        shown = (await _shown_to(client, "south"))[int(attached)]
    assert shown["after"] == recorded
    assert shown["withheld"] == ["after.content_already_stored"]


async def test_installation_wide_readers_see_legacy_entries_verbatim(trail: Trail) -> None:
    trail.moved("site:north")
    trail.wrote("evidence_attached", "site:south", after={"content_already_stored": False})
    trail.upgrade()

    async with _served(trail) as client:
        moved, attached = [entry for _, entry in sorted((await _entries(client, ACTOR)).items())]
    assert moved["before"]["site_id"] == "south"
    assert moved["after"]["site_id"] == "north"
    assert moved["scope"] == "site:north"
    assert attached["after"] == {"content_already_stored": False}
    assert moved["withheld"] == attached["withheld"] == []


def _record_a_site(connection: Connection) -> None:
    connection.execute(
        text(
            "INSERT INTO audit_entries (occurred_at, actor, entity_type, entity_id, action,"
            " resource_scope) VALUES ('2026-01-02 00:00:00', 'ada', 'asset', 'ups', 'updated',"
            " 'site:south')"
        )
    )


def test_downgrade_refuses_to_discard_resource_scopes(trail: Trail) -> None:
    trail.wrote("created", "site:south")
    trail.upgrade_to_0007()
    with trail.engine.begin() as connection:
        _record_a_site(connection)
    rows = trail.rows()

    with pytest.raises(CommandError, match=r"Refusing to downgrade 0007.*\(1\)"):
        command.downgrade(build_alembic_config(trail.url), "0006")

    assert current_revision(trail.url) == "0007"
    assert trail.rows() == rows


def test_downgrade_takes_back_what_the_upgrade_added(trail: Trail) -> None:
    trail.wrote("created", "site:south")
    rows, triggers = trail.rows(), trail.triggers()
    trail.upgrade()
    trail.engine.dispose()

    command.downgrade(build_alembic_config(trail.url), "0006")

    assert (trail.rows(), trail.triggers()) == (rows, triggers)
    trail.upgrade()
    assert trail.rows() == [{**row, "resource_scope": None} for row in rows]


def test_downgrade_names_the_sqlite_release_it_needs(
    trail: Trail, monkeypatch: pytest.MonkeyPatch
) -> None:
    if trail.engine.dialect.name != "sqlite":
        pytest.skip("PostgreSQL drops a column in every release")
    trail.upgrade_to_0007()
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 1))
    with pytest.raises(CommandError, match=r"SQLite 3\.35"):
        command.downgrade(build_alembic_config(trail.url), "0006")
    assert current_revision(trail.url) == "0007"


def test_0007_keeps_the_append_only_triggers(trail: Trail) -> None:
    trail.wrote("created", "site:south")
    before = trail.triggers()
    trail.upgrade_to_0007()

    after = trail.triggers()
    assert set(after) - set(before) == {"trg_audit_entries_resource_scope_required"}
    assert {name: after[name] for name in before} == before
    for statement in (
        "UPDATE audit_entries SET resource_scope = 'site:south'",
        "DELETE FROM audit_entries",
    ):
        with (
            pytest.raises(DatabaseError, match="audit_entries is append-only"),
            trail.engine.begin() as connection,
        ):
            connection.execute(text(statement))


def _plan(engine: Engine, connection: Connection, query: Any) -> str:
    sql = query.compile(engine, compile_kwargs={"literal_binds": True})
    explain = "EXPLAIN QUERY PLAN" if engine.dialect.name == "sqlite" else "EXPLAIN"
    return "\n".join(str(row) for row in connection.execute(text(f"{explain} {sql}")))


def test_a_site_trail_page_uses_the_indexes_of_the_read_predicate(trail: Trail) -> None:
    """The page and its total, on a trail with as many old entries as new ones."""
    sites = [f"site:{n}" for n in range(50)]
    entries: list[dict[str, Any]] = [
        {
            "occurred_at": START,
            "actor": "ada",
            "entity_type": "maintenance_order",
            "entity_id": "order",
            "action": "created",
            "scope": sites[n % 50],
        }
        for n in range(3000)
    ]
    tables = MetaData()
    tables.reflect(trail.engine, only=["audit_entries"])
    with trail.engine.begin() as connection:
        connection.execute(tables.tables["audit_entries"].insert(), entries)
    trail.upgrade()

    with Session(trail.engine) as session:
        session.execute(
            insert(AuditEntry), [entry | {"resource_scope": entry["scope"]} for entry in entries]
        )
        reader = User(username="kim", display_name="Kim", role="viewer", is_active=True)
        session.add(reader)
        session.flush()
        session.add(SiteGrant(user_id=reader.id, site_id="south"))
        session.commit()
        readable = SiteAccess(session, reader).readable(AuditEntry)
        session.execute(text("ANALYZE"))
        session.commit()

    page = select(AuditEntry).where(readable).order_by(AuditEntry.id.desc()).limit(50)
    total = select(func.count()).select_from(AuditEntry).where(readable)
    with trail.engine.begin() as connection:
        if trail.engine.dialect.name == "postgresql":
            # Which index can serve the filter, and not what a small table costs.
            connection.execute(text("SET LOCAL enable_seqscan = off"))
            connection.execute(text("SET LOCAL enable_indexscan = off"))
        for query in (page, total):
            plan = _plan(trail.engine, connection, query)
            assert "ix_audit_entries_resource_scope_id" in plan, plan
            assert "ix_audit_entries_legacy_scope_id" in plan, plan
