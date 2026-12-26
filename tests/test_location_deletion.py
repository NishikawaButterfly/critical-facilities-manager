"""A location cannot be deleted from under a record that refers to it.

Each guard of the deletion counts the records that refer to the location.
A count is a question about one moment: a record created between the count
and the delete is not in it. These tests stop one of the two requests just
before it writes, let the other run, and check that the location and the
record never end up without each other.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from typing import Any, NamedTuple

import pytest
from httpx import AsyncClient
from sqlalchemy import Engine, event, func, select, update
from sqlalchemy.orm import Session

from cfm.api.assets import create_asset_endpoint, update_asset_endpoint
from cfm.api.locations import create_location_endpoint
from cfm.api.punch_items import create_punch_item_endpoint
from cfm.authz import SiteAccess
from cfm.database import build_engine
from cfm.domain import (
    AssetCriticality,
    LocationKind,
    PunchItemCategory,
    PunchItemSeverity,
)
from cfm.errors import DomainError
from cfm.migrate import upgrade_to_head
from cfm.models import Asset, AuditEntry, Location, PunchItem, SiteGrant, User
from cfm.schemas import AssetCreate, AssetUpdate, LocationCreate, PunchItemCreate
from cfm.services.locations import delete_location, update_location
from cfm.services.site_grants import create_site_grant

from . import conftest

Work = Callable[[Session], object]

RELEASED = "TEMP"
"""The code of the empty site that the tests delete."""


class Reference(NamedTuple):
    """One way to make a record refer to the site under deletion."""

    create: Work
    writes: str
    """How the statement that writes the reference starts."""
    column: Any
    refusal: str
    """What the deletion answers once the reference is there."""
    location_gone: str
    """What the creation answers once the site is gone."""


def _site(session: Session, code: str = RELEASED) -> Location:
    return session.scalars(select(Location).where(Location.code == code)).one()


def _request(endpoint: Callable[..., object], session: Session, *arguments: object) -> object:
    """Call an endpoint as the server does: each request has a context of its own."""
    access = SiteAccess(session, session.scalars(select(User)).one())
    return copy_context().run(endpoint, *arguments, session, "ada", access)


def _add_building(session: Session) -> object:
    building = LocationCreate(
        kind=LocationKind.BUILDING, code="B1", name="Plant building", parent_id=_site(session).id
    )
    return _request(create_location_endpoint, session, building)


def _add_asset(session: Session, code: str = RELEASED) -> object:
    asset = AssetCreate(
        tag=f"UPS-{code}",
        name="UPS",
        asset_type="ups",
        criticality=AssetCriticality.CRITICAL,
        location_id=_site(session, code).id,
    )
    return _request(create_asset_endpoint, session, asset)


def _move_asset(session: Session) -> object:
    asset_id = session.scalars(select(Asset.id)).one()
    move = AssetUpdate(location_id=_site(session).id)
    return _request(update_asset_endpoint, session, asset_id, move)


def _raise_punch_item(session: Session) -> object:
    item = PunchItemCreate(
        location_id=_site(session).id,
        category=PunchItemCategory.DOCUMENTATION,
        severity=PunchItemSeverity.MINOR,
        title="As-built cable schedule missing",
    )
    return _request(create_punch_item_endpoint, session, item)


def _grant_site(session: Session) -> object:
    user = session.scalars(select(User)).one()
    return create_site_grant(session, "ada", user, site_id=_site(session).id)


REFERENCES = {
    "child location": Reference(
        _add_building,
        "INSERT INTO locations",
        Location.parent_id,
        "location.has_children",
        "location.parent_not_found",
    ),
    "asset": Reference(
        _add_asset,
        "INSERT INTO assets",
        Asset.location_id,
        "location.has_assets",
        "asset.location_not_found",
    ),
    "moved asset": Reference(
        _move_asset,
        "UPDATE assets",
        Asset.location_id,
        "location.has_assets",
        "asset.location_not_found",
    ),
    "punch item": Reference(
        _raise_punch_item,
        "INSERT INTO punch_items",
        PunchItem.location_id,
        "location.has_punch_items",
        "punch_item.location_not_found",
    ),
    "site grant": Reference(
        _grant_site,
        "INSERT INTO site_grants",
        SiteGrant.site_id,
        "location.has_site_grants",
        "site_grant.site_not_found",
    ),
}


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A database with two sites: one with an asset, and an empty one to delete."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            user = User(username="ben", display_name="Ben", role="engineer", is_active=True)
            session.add(user)
            session.flush()
            session.add(SiteGrant(user_id=user.id, site_id=None))
            for code in ("HOME", RELEASED):
                session.add(Location(kind="site", code=code, name=f"Campus {code}"))
            _add_asset(session, "HOME")
        yield engine
    finally:
        engine.dispose()


def _delete_the_site(session: Session) -> object:
    return delete_location(session, "ada", _site(session))


def _refusal(engine: Engine, work: Work) -> str | None:
    with Session(engine) as session:
        try:
            work(session)
        except DomainError as refusal:
            return refusal.error_code
    return None


def _interleave(engine: Engine, first: Work, stops_before: str, second: Work) -> list[str | None]:
    """Run ``second`` while ``first`` waits before its statement ``stops_before``.

    Returns what each was refused with, or ``None`` if it went through.
    """
    stopped, go_on = threading.Event(), threading.Event()

    def pause(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith(stops_before) and not stopped.is_set():
            stopped.set()
            assert go_on.wait(20)

    event.listen(engine, "before_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(2) as pool:
            paused = pool.submit(_refusal, engine, first)
            assert stopped.wait(20)
            other = pool.submit(_refusal, engine, second)
            wait([other], timeout=0.5)
            go_on.set()
            return [paused.result(), other.result()]
    finally:
        event.remove(engine, "before_cursor_execute", pause)


def _references(engine: Engine, column: Any) -> int:
    """How many records refer to a location that is not the asset's own site."""
    with Session(engine) as session:
        home = _site(session, "HOME").id
        return (
            session.scalar(select(func.count(column)).where(column.is_not(None), column != home))
            or 0
        )


def _site_exists(engine: Engine) -> bool:
    with Session(engine) as session:
        return bool(session.scalar(select(func.count()).where(Location.code == RELEASED)))


@pytest.mark.parametrize("kind", REFERENCES)
def test_a_deletion_waits_for_a_reference_being_created(engine: Engine, kind: str) -> None:
    reference = REFERENCES[kind]
    refusals = _interleave(engine, reference.create, reference.writes, _delete_the_site)
    assert refusals == [None, reference.refusal]
    assert _site_exists(engine)
    assert _references(engine, reference.column) == 1


@pytest.mark.parametrize("kind", REFERENCES)
def test_a_reference_waits_for_a_deletion_under_way(engine: Engine, kind: str) -> None:
    reference = REFERENCES[kind]
    refusals = _interleave(engine, _delete_the_site, "DELETE FROM locations", reference.create)
    assert refusals == [None, reference.location_gone]
    assert not _site_exists(engine)
    assert _references(engine, reference.column) == 0


def test_two_deletions_of_one_location_answer_once(engine: Engine) -> None:
    refusals = _interleave(engine, _delete_the_site, "DELETE FROM locations", _delete_the_site)
    assert refusals == [None, "location.not_found"]


def test_a_deletion_records_the_location_as_the_lock_found_it(engine: Engine) -> None:
    """A rename that commits between the read and the lock is in the audit entry."""
    with Session(engine) as session, Session(engine) as other:
        location = _site(session)
        update_location(other, "ben", _site(other), {"name": "Renamed"})
        delete_location(session, "ada", location)
        entry = session.scalars(select(AuditEntry).where(AuditEntry.action == "deleted")).one()
    assert entry.before is not None
    assert entry.before["name"] == "Renamed"


def test_the_site_of_an_asset_that_stands_elsewhere_stays(engine: Engine) -> None:
    """An asset names its site besides its location, and that is a reference too."""
    with Session(engine) as session:
        session.execute(update(Asset).values(site_id=_site(session).id))
        session.commit()
    assert _refusal(engine, _delete_the_site) == "location.has_assets"


@pytest.mark.anyio
async def test_a_location_with_punch_items_cannot_be_deleted(client: AsyncClient) -> None:
    """A punch item is a record: it cannot be deleted, so its location stays."""
    hierarchy = await conftest.create_hierarchy(client)
    room_id = hierarchy["room"]["id"]
    item = await conftest.create_punch_item(client, location_id=room_id)
    refused = await client.delete(f"/api/v1/locations/{room_id}", headers=conftest.ACTOR)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error_code"] == "location.has_punch_items"
    kept = await client.get(f"/api/v1/punch-items/{item['id']}")
    assert kept.json()["location_id"] == room_id
    assert (await client.get(f"/api/v1/locations/{room_id}")).status_code == 200
