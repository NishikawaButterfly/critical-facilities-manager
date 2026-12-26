"""Two requests that want one unique value at the same moment.

A service reads whether the value is free, and a unique key of the database
stands behind the check. The request that loses gets the refusal of the check,
and not the error of the database, and it leaves nothing in the audit trail.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cfm.api.assets import create_asset_endpoint, update_asset_endpoint
from cfm.api.locations import create_location_endpoint, update_location_endpoint
from cfm.api.procedures import create_new_version_endpoint
from cfm.api.users import create_site_grant_endpoint, create_user_endpoint
from cfm.database import build_engine
from cfm.domain import AssetCriticality, LocationKind, UserRole
from cfm.errors import ConflictError
from cfm.migrate import upgrade_to_head
from cfm.models import Asset, Location, Procedure, SiteGrant, User
from cfm.schemas import (
    AssetCreate,
    AssetUpdate,
    LocationCreate,
    LocationUpdate,
    SiteGrantCreate,
    UserCreate,
)
from cfm.services.unique_keys import flush_unique

from .conftest import Work, refusal, refusal_of_the_second, request_on, trail

WRITES_ITS_ENTRY = "INSERT INTO audit_entries"
"""By then the value is in the table, and the transaction is still open."""


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A site with one building, one asset and one approved procedure, and no trail."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            session.add(User(id="ben", username="ben", display_name="B", role="engineer"))
            session.add(Location(id="site", kind="site", code="HOME", name="Campus"))
            session.add(
                Procedure(
                    id="mop",
                    kind="mop",
                    status="approved",
                    title="Battery replacement",
                    steps=["Isolate."],
                    version=1,
                    last_edited_by="priya",
                )
            )
            session.flush()
            session.add(SiteGrant(user_id="ben", site_id=None))
            session.add(
                Location(id="hall", kind="building", code="HALL", name="Hall", parent_id="site")
            )
            session.add(
                Asset(
                    id="ups",
                    tag="UPS-0",
                    name="UPS",
                    asset_type="ups",
                    criticality="critical",
                    status="operational",
                    location_id="site",
                    site_id="site",
                )
            )
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _add_location(kind: LocationKind, parent_id: str | None) -> Work:
    body = LocationCreate(kind=kind, code="NEW", name="New", parent_id=parent_id)
    return lambda session: request_on(create_location_endpoint, session, body)


def _rename_location(location_id: str) -> Work:
    body = LocationUpdate(code="NEW")
    return lambda session: request_on(update_location_endpoint, session, location_id, body)


def _add_asset(session: Session) -> object:
    body = AssetCreate(
        tag="UPS-1",
        name="UPS",
        asset_type="ups",
        criticality=AssetCriticality.CRITICAL,
        location_id="site",
    )
    return request_on(create_asset_endpoint, session, body)


def _rename_asset(session: Session) -> object:
    return request_on(update_asset_endpoint, session, "ups", AssetUpdate(tag="UPS-1"))


def _add_user(session: Session) -> object:
    body = UserCreate(username="eve", display_name="Eve", role=UserRole.ENGINEER)
    return create_user_endpoint(body, session, "ada")


def _add_version(session: Session) -> object:
    return request_on(create_new_version_endpoint, session, "mop")


def _add_grant(site_id: str | None) -> Work:
    body = SiteGrantCreate(site_id=site_id)
    return lambda session: create_site_grant_endpoint("ben", body, session, "ada")


def _revoke_everything(engine: Engine) -> None:
    with Session(engine) as session:
        session.delete(session.scalars(select(SiteGrant)).one())
        session.commit()


ADD_SITE = _add_location(LocationKind.SITE, None)
ADD_BUILDING = _add_location(LocationKind.BUILDING, "site")


@pytest.mark.parametrize(
    ("first", "second", "refused"),
    [
        pytest.param(ADD_SITE, ADD_SITE, "location.duplicate_code", id="two sites"),
        pytest.param(
            ADD_SITE, _rename_location("site"), "location.duplicate_code", id="a site renamed"
        ),
        pytest.param(ADD_BUILDING, ADD_BUILDING, "location.duplicate_code", id="two buildings"),
        pytest.param(
            ADD_BUILDING,
            _rename_location("hall"),
            "location.duplicate_code",
            id="a building renamed",
        ),
        pytest.param(_add_asset, _add_asset, "asset.duplicate_tag", id="two assets"),
        pytest.param(_add_asset, _rename_asset, "asset.duplicate_tag", id="an asset renamed"),
        pytest.param(_add_user, _add_user, "user.username_taken", id="two users"),
        pytest.param(_add_version, _add_version, "procedure.successor_exists", id="two versions"),
        pytest.param(_add_grant("site"), _add_grant("site"), "site_grant.duplicate", id="a grant"),
    ],
)
def test_the_second_request_gets_the_refusal_of_the_check(
    engine: Engine, first: Work, second: Work, refused: str
) -> None:
    assert refusal_of_the_second(engine, first, WRITES_ITS_ENTRY, second) == refused
    assert len(trail(engine)) == 1


def test_a_user_gets_one_installation_wide_grant(engine: Engine) -> None:
    """No key stops this one, because its site is null and nulls are not equal."""
    _revoke_everything(engine)
    everywhere = _add_grant(None)
    refused = refusal_of_the_second(engine, everywhere, WRITES_ITS_ENTRY, everywhere)
    assert refused == "site_grant.duplicate"
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(SiteGrant)) == 1


def test_the_database_refuses_two_sites_with_one_code(engine: Engine) -> None:
    """Also when they do not come through the application."""

    def insert(**values: Any) -> None:
        with Session(engine) as session:
            session.add(Location(name="Another", **values))
            session.commit()

    with pytest.raises(IntegrityError):
        insert(kind="site", code="HOME")
    insert(kind="building", code="HOME", parent_id="site")
    insert(kind="site", code="HALL")


def test_another_error_of_the_database_is_not_taken_for_a_duplicate(engine: Engine) -> None:
    def leave_out_the_name(session: Session) -> object:
        session.add(Location(kind="site", code="NEW", name=None))
        flush_unique(session, ConflictError("Not one.", error_code="location.duplicate_code"))
        return None

    with pytest.raises(IntegrityError):
        refusal(engine, leave_out_the_name)
