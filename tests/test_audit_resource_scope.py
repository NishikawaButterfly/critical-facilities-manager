"""Every audit entry says which site it concerns, next to the authority behind it.

``scope`` names the authority that let a write through and ``resource_scope``
the site of the record it was made on. Both are stored with the entry. A reader
limited to one site gets the entries that concern it, whoever wrote them, and
nothing of another site.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from cfm.api.assets import create_asset_endpoint, update_asset_endpoint
from cfm.api.constraints import create_constraint_endpoint, retire_constraint_endpoint
from cfm.audit import record_audit
from cfm.authz import SiteAccess
from cfm.database import build_engine, get_session
from cfm.domain import AssetCriticality, ConstraintKind
from cfm.migrate import upgrade_to_head
from cfm.models import Asset, AuditEntry, Constraint, Location, SiteGrant, User
from cfm.schemas import AssetCreate, AssetUpdate, ConstraintCreate

from .conftest import (
    ACTOR,
    ADMIN,
    APPROVER,
    create_asset,
    create_constraint,
    create_hierarchy,
    create_location,
    create_procedure,
    create_scoped_user,
    interleave,
    populate_site,
    request_on,
)

pytestmark = pytest.mark.anyio

Entry = dict[str, Any]

PHOTO = b"thermal image of the output breaker"


async def _trail(client: AsyncClient, headers: dict[str, str], **filters: str) -> list[Entry]:
    """The entries this caller is shown, newest first, and counted as many."""
    items: list[Entry] = []
    while True:
        page = await client.get(
            "/api/v1/audit-entries",
            params={**filters, "limit": 200, "offset": len(items)},
            headers=headers,
        )
        assert page.status_code == 200, page.text
        items += page.json()["items"]
        if not page.json()["items"]:
            assert page.json()["total"] == len(items)
            return items


async def _write(
    client: AsyncClient,
    headers: dict[str, str],
    path: str,
    body: dict[str, Any] | None = None,
    method: str = "POST",
) -> Any:
    response = await client.request(method, f"/api/v1/{path}", json=body, headers=headers)
    assert response.is_success, f"{method} {path}: {response.text}"
    return response.json() if response.content else None


async def _attach(client: AsyncClient, headers: dict[str, str], path: str) -> None:
    file = {"file": ("breaker.jpg", PHOTO, "image/jpeg")}
    response = await client.post(f"/api/v1/{path}/evidence-files", files=file, headers=headers)
    assert response.status_code == 201, response.text


def _site(entity: dict[str, Any]) -> str:
    return f"site:{entity['id']}"


WORK_ON_A_SITE = {
    "location": {"created", "updated", "deleted"},
    "asset": {"created", "updated", "status_changed"},
    "maintenance_order": {
        "created",
        "updated",
        "status_changed",
        "created_from_incident",
        "evidence_attached",
    },
    "work_permit": {"created", "status_changed", "evidence_attached"},
    "incident": {"created", "status_changed", "corrective_order_created"},
    "commissioning_test": {
        "created",
        "evidence_added",
        "status_changed",
        "punch_item_created",
        "evidence_attached",
    },
    "punch_item": {
        "created",
        "status_changed",
        "created_from_commissioning_test",
        "evidence_attached",
    },
}
"""What :func:`_work_on` leaves in the trail, by the kind of record."""


async def _work_on(client: AsyncClient, by: dict[str, str], site: dict[str, Any]) -> None:
    """Every kind of write that one site allows, by one engineer."""
    room = await _write(
        client,
        by,
        "locations",
        {"kind": "building", "code": "B2", "name": "Annex", "parent_id": site["site"]["id"]},
    )
    await _write(client, by, f"locations/{room['id']}", {"name": "Annex 2"}, "PATCH")
    await _write(client, by, f"locations/{room['id']}", method="DELETE")
    asset = await _write(
        client,
        by,
        "assets",
        {
            "tag": "CRAC-01",
            "name": "Cooling unit",
            "asset_type": "crac",
            "criticality": "high",
            "location_id": site["room"]["id"],
        },
    )
    unit = f"assets/{asset['id']}"
    await _write(client, by, unit, {"location_id": site["floor"]["id"]}, "PATCH")
    await _write(client, by, f"{unit}/transition", {"to_status": "installed"})

    on_asset = {"asset_id": asset["id"]}
    order = await _write(
        client,
        by,
        "maintenance-orders",
        {**on_asset, "order_type": "preventive", "title": "Filters", "due_date": "2026-09-01"},
    )
    path = f"maintenance-orders/{order['id']}"
    await _write(client, by, path, {"title": "Filters and belts"}, "PATCH")
    await _write(client, by, f"{path}/schedule")
    await _attach(client, by, path)
    permit = await _write(client, by, "work-permits", {"order_id": order["id"], "scope": "Fans."})
    await _attach(client, by, f"work-permits/{permit['id']}")
    await _write(client, APPROVER, f"work-permits/{permit['id']}/issue")
    await _write(client, by, f"work-permits/{permit['id']}/revoke", {})

    incident = await _write(
        client, by, "incidents", {**on_asset, "severity": "high", "title": "Tripped"}
    )
    path = f"incidents/{incident['id']}"
    await _write(client, by, f"{path}/start-investigation")
    await _write(client, by, f"{path}/corrective-order", {"due_date": "2026-09-01"})

    test = await _write(
        client,
        by,
        "commissioning-tests",
        {**on_asset, "title": "Load transfer", "planned_date": "2026-08-20"},
    )
    path = f"commissioning-tests/{test['id']}"
    await _write(client, by, f"{path}/evidence", {"note": "Reading nominal."})
    await _attach(client, by, path)
    await _write(client, by, f"{path}/fail", {"witness": "test-witness"})
    item = await _write(client, by, f"{path}/punch-item", {"severity": "major"})
    await _attach(client, by, f"punch-items/{item['id']}")
    await _write(client, by, f"punch-items/{item['id']}/start")


@pytest.mark.parametrize("authority", ["installation", "site"])
async def test_every_entry_records_the_site_and_the_authority(
    client: AsyncClient, authority: str
) -> None:
    """The site is the record's own. The authority is the grant that let the write through."""
    site = await create_hierarchy(client, "A")
    label = _site(site["site"])
    _, reader = await create_scoped_user(client, "site-reader", site_ids=[site["site"]["id"]])
    _, engineer = await create_scoped_user(
        client, "working-eng", site_ids=None if authority == "installation" else [label[5:]]
    )

    await _work_on(client, engineer, site)

    entries = await _trail(client, reader, actor="working-eng")
    recorded: dict[str, set[str]] = {}
    for entry in entries:
        recorded.setdefault(entry["entity_type"], set()).add(entry["action"])
    assert recorded == WORK_ON_A_SITE
    assert {entry["resource_scope"] for entry in entries} == {label}
    assert {entry["scope"] for entry in entries} == {
        "installation" if authority == "installation" else label
    }


async def test_a_site_grant_is_recorded_over_an_installation_wide_one(client: AsyncClient) -> None:
    """Of two sites the author holds a grant on one, next to a grant on all of them."""
    near = await create_hierarchy(client, "A")
    far = await create_hierarchy(client, "B")
    user, both = await create_scoped_user(client, "two-grants", site_ids=[near["site"]["id"]])
    await _write(client, ADMIN, f"users/{user['id']}/site-grants", {"site_id": None})
    asset = await create_asset(client, near["room"]["id"])

    await _write(client, both, f"assets/{asset['id']}", {"location_id": far["room"]["id"]}, "PATCH")

    arrived, left = await _trail(client, ACTOR, actor="two-grants")
    assert (left["resource_scope"], left["scope"]) == (_site(near["site"]), _site(near["site"]))
    assert (arrived["resource_scope"], arrived["scope"]) == (_site(far["site"]), "installation")


async def test_what_belongs_to_no_site_is_recorded_as_the_installations(
    client: AsyncClient,
) -> None:
    site = await create_hierarchy(client, "A")
    pair = [await create_asset(client, site["room"]["id"], tag=f"UPS-{n}") for n in range(2)]
    procedure = await create_procedure(client)
    path = f"procedures/{procedure['id']}"
    await _write(client, ACTOR, path, {"title": "Fan swap"}, "PATCH")
    await _write(client, APPROVER, f"{path}/approve")
    await _write(client, ACTOR, f"{path}/new-version")
    await _write(client, ACTOR, f"{path}/retire")
    constraint = await create_constraint(client, [asset["id"] for asset in pair])
    await _write(client, ACTOR, f"constraints/{constraint['id']}/retire")
    user, _ = await create_scoped_user(client, "someone", site_ids=[site["site"]["id"]])
    path = f"users/{user['id']}"
    token = await _write(client, ADMIN, f"{path}/tokens", {"label": "spare"})
    await _write(client, ADMIN, f"{path}/tokens/{token['id']}/revoke")
    grant = await _write(client, ADMIN, f"{path}/site-grants", {"site_id": None})
    await _write(client, ADMIN, f"{path}/site-grants/{grant['id']}", method="DELETE")
    await _write(client, ADMIN, f"{path}/deactivate")

    entries = await _trail(client, ADMIN)
    unsited = {"procedure", "constraint", "user", "api_token", "site_grant"}
    assert {(entry["entity_type"], entry["scope"]) for entry in entries if entry["scope"]} == {
        ("asset", "installation"),
        ("constraint", "installation"),
        ("location", "installation"),
        ("procedure", "installation"),
    }
    assert {
        (entry["entity_type"], entry["resource_scope"])
        for entry in entries
        if entry["entity_type"] in unsited
    } == {(kind, "installation") for kind in unsited}


async def test_a_site_is_its_own_resource(client: AsyncClient) -> None:
    site = await create_location(client, "site", "CAMP-A", "Campus A")
    await _write(client, ACTOR, f"locations/{site['id']}", {"name": "Campus One"}, "PATCH")
    await _write(client, ACTOR, f"locations/{site['id']}", method="DELETE")

    entries = await _trail(client, ACTOR, entity_id=site["id"])
    assert [entry["action"] for entry in entries] == ["deleted", "updated", "created"]
    assert {(entry["resource_scope"], entry["scope"]) for entry in entries} == {
        (_site(site), "installation")
    }


async def test_installation_wide_work_on_a_site_is_in_that_sites_trail(
    client: AsyncClient,
) -> None:
    own = await populate_site(client, "A")
    other = await populate_site(client, "B")
    _, reader = await create_scoped_user(client, "site-reader", site_ids=[own["site"]["id"]])

    entries = await _trail(client, reader)

    assert {entry["entity_id"] for entry in entries} == {entity["id"] for entity in own.values()}
    assert {entry["scope"] for entry in entries} == {"installation"}
    for entity in other.values():
        assert await _trail(client, reader, entity_id=entity["id"]) == []


@pytest.mark.parametrize("authority", ["two-site", "installation-wide"])
async def test_a_cross_site_move_writes_one_entry_per_side(
    client: AsyncClient, authority: str
) -> None:
    source = await create_hierarchy(client, "A")
    target = await create_hierarchy(client, "B")
    sites = [source["site"]["id"], target["site"]["id"]]
    _, mover = await create_scoped_user(
        client, "mover", site_ids=sites if authority == "two-site" else None
    )
    _, at_source = await create_scoped_user(client, "at-source", site_ids=sites[:1])
    _, at_target = await create_scoped_user(client, "at-target", site_ids=sites[1:])
    asset = await create_asset(client, source["room"]["id"], tag="UPS-A-01")

    moved = await _write(
        client,
        mover,
        f"assets/{asset['id']}",
        {"location_id": target["room"]["id"], "tag": "UPS-B-01"},
        "PATCH",
    )

    arrived, left = await _trail(client, ACTOR, actor="mover")
    assert await _trail(client, at_source, actor="mover") == [left]
    assert await _trail(client, at_target, actor="mover") == [arrived]
    assert (left["action"], arrived["action"]) == ("transferred_out", "transferred_in")
    for entry, site in ((left, source), (arrived, target)):
        assert entry["entity_id"] == asset["id"]
        assert entry["resource_scope"] == _site(site["site"])
        assert entry["scope"] == (
            _site(site["site"]) if authority == "two-site" else "installation"
        )
    # Each side has the asset as it was there, and a number to match the two by.
    snapshot = {
        key: asset[key]
        for key in ("id", "tag", "name", "asset_type", "criticality", "status", "location_id")
    }
    assert left["before"] == {**snapshot, "site_id": source["site"]["id"]}
    assert arrived["after"] == {
        **snapshot,
        "tag": "UPS-B-01",
        "location_id": target["room"]["id"],
        "site_id": target["site"]["id"],
    }
    assert moved["site_id"] == target["site"]["id"]
    assert set(left["after"]) == {"transfer_id"}
    assert left["after"] == arrived["before"]
    assert left["occurred_at"] == arrived["occurred_at"]
    for entity in target.values():
        assert entity["id"] not in json.dumps(left)
    for entity in source.values():
        assert entity["id"] not in json.dumps(arrived)


async def test_two_moves_carry_two_transfer_ids(client: AsyncClient) -> None:
    here = await create_hierarchy(client, "A")
    there = await create_hierarchy(client, "B")
    asset = await create_asset(client, here["room"]["id"])
    for room in (there["room"], here["room"]):
        await _write(client, ACTOR, f"assets/{asset['id']}", {"location_id": room["id"]}, "PATCH")

    back_in, back_out, moved_in, moved_out, _ = await _trail(client, ACTOR, entity_type="asset")
    assert moved_out["after"] == moved_in["before"] != back_out["after"] == back_in["before"]


async def test_a_rename_carried_by_a_move_is_recorded_on_its_own_side(client: AsyncClient) -> None:
    """The site that the asset left does not learn what it is called now, nor the reverse."""
    source = await create_hierarchy(client, "A")
    target = await create_hierarchy(client, "B")
    asset = await create_asset(client, source["room"]["id"], tag="OLD-TAG", name="Old name")
    readers = [
        (await create_scoped_user(client, name, site_ids=[site["site"]["id"]]))[1]
        for name, site in (("at-source", source), ("at-target", target))
    ]
    await _write(
        client,
        ACTOR,
        f"assets/{asset['id']}",
        {"location_id": target["room"]["id"], "tag": "NEW-TAG", "name": "New name"},
        "PATCH",
    )

    at_source, at_target = [
        json.dumps(await _trail(client, reader, entity_type="asset")) for reader in readers
    ]
    assert "OLD-TAG" in at_source
    assert "Old name" in at_source
    assert "NEW-TAG" not in at_source
    assert "New name" not in at_source
    assert "NEW-TAG" in at_target
    assert "OLD-TAG" not in at_target
    assert "Old name" not in at_target


async def test_a_move_within_a_site_stays_one_entry(client: AsyncClient) -> None:
    site = await create_hierarchy(client, "A")
    asset = await create_asset(client, site["room"]["id"])
    await _write(
        client, ACTOR, f"assets/{asset['id']}", {"location_id": site["floor"]["id"]}, "PATCH"
    )

    moved, _ = await _trail(client, ACTOR, entity_type="asset")
    assert moved["action"] == "updated"
    assert moved["resource_scope"] == _site(site["site"])
    assert moved["before"] == {"location_id": site["room"]["id"]}
    assert moved["after"] == {"location_id": site["floor"]["id"]}


async def test_a_constraint_is_recorded_on_each_member_assets_site(client: AsyncClient) -> None:
    sites = [await create_hierarchy(client, suffix) for suffix in "AB"]
    assets = [
        await create_asset(client, site["room"]["id"], tag=f"UPS-{n}")
        for n, site in enumerate(sites)
    ]
    readers = [
        (await create_scoped_user(client, f"reader-{n}", site_ids=[site["site"]["id"]]))[1]
        for n, site in enumerate(sites)
    ]
    constraint = await create_constraint(client, [asset["id"] for asset in assets])
    await _write(client, ACTOR, f"constraints/{constraint['id']}/retire")

    named = {
        "constraint_id": constraint["id"],
        "kind": constraint["kind"],
        "name": constraint["name"],
    }
    for site, asset, reader in zip(sites, assets, readers, strict=True):
        retired, joined, _ = await _trail(client, reader, entity_id=asset["id"])
        assert (joined["action"], joined["before"], joined["after"]) == (
            "constraint_joined",
            None,
            named,
        )
        assert (retired["action"], retired["before"], retired["after"]) == (
            "constraint_retired",
            named,
            None,
        )
        for entry in (joined, retired):
            assert entry["entity_type"] == "asset"
            assert entry["resource_scope"] == _site(site["site"])
            assert entry["scope"] == "installation"
        # The constraint's own entries list its members on both sites.
        assert await _trail(client, reader, entity_type="constraint") == []


async def test_nothing_in_a_site_readers_trail_names_another_site(client: AsyncClient) -> None:
    """All that two sites can share: moves both ways, a constraint, and the same file."""
    own = await populate_site(client, "A")
    other = await populate_site(client, "B")
    _, reader = await create_scoped_user(client, "site-reader", site_ids=[own["site"]["id"]])
    coming = await create_asset(client, other["room"]["id"], tag="COMING-B", name="Named on B")
    going = await create_asset(client, own["room"]["id"], tag="GOING-A")
    await create_constraint(client, [own["asset"]["id"], other["asset"]["id"]])
    for asset, room, tag in (
        (coming, own["room"], "COMING-A"),
        (going, other["room"], "GOING-B"),
    ):
        await _write(
            client,
            ACTOR,
            f"assets/{asset['id']}",
            {"location_id": room["id"], "tag": tag, "name": "Renamed"},
            "PATCH",
        )
    for site in (other, own):
        await _attach(client, ACTOR, f"maintenance-orders/{site['order']['id']}")

    entries = await _trail(client, reader)

    shown = json.dumps(entries)
    hidden = [entity["id"] for entity in other.values()]
    hidden += ["CAMP-B", "Campus B", "UPS-B-01", "COMING-B", "Named on B", "GOING-B"]
    assert [value for value in hidden if value in shown] == []
    # A shared asset is named by its id, and what was made of it here is shown.
    assert {coming["id"], going["id"]} < {entry["entity_id"] for entry in entries}
    # Neither does the total say that there is more.
    assert await _trail(client, reader, entity_id=other["asset"]["id"]) == []


async def test_a_site_reader_is_not_told_that_the_bytes_were_stored_before(
    client: AsyncClient,
) -> None:
    """The flag would tell that another site holds the same file."""
    own = await populate_site(client, "A")
    other = await populate_site(client, "B")
    _, reader = await create_scoped_user(client, "site-reader", site_ids=[own["site"]["id"]])
    for site in (other, own):
        await _attach(client, ACTOR, f"maintenance-orders/{site['order']['id']}")
    order = {"entity_id": own["order"]["id"]}

    shown = (await _trail(client, reader, **order))[0]
    stored = (await _trail(client, ACTOR, **order))[0]

    assert stored["after"]["content_already_stored"] is True
    assert stored["withheld"] == []
    assert shown["withheld"] == ["after.content_already_stored"]
    del stored["after"]["content_already_stored"]
    assert shown["after"] == stored["after"]


async def test_the_site_of_an_entry_does_not_follow_the_asset(client: AsyncClient) -> None:
    """What happened on A stays in A's trail after the asset has left for B."""
    source = await create_hierarchy(client, "A")
    target = await create_hierarchy(client, "B")
    asset = await create_asset(client, source["room"]["id"])
    readers = [
        (await create_scoped_user(client, name, site_ids=[site["site"]["id"]]))[1]
        for name, site in (("at-source", source), ("at-target", target))
    ]
    before = await _trail(client, readers[0], entity_id=asset["id"])
    await _write(
        client, ACTOR, f"assets/{asset['id']}", {"location_id": target["room"]["id"]}, "PATCH"
    )

    after = await _trail(client, readers[0], entity_id=asset["id"])
    assert after[1:] == before
    arrived = await _trail(client, readers[1], entity_id=asset["id"])
    assert [entry["action"] for entry in arrived] == ["transferred_in"]


async def test_an_entry_for_a_site_no_check_admitted_fails_closed(
    app: FastAPI, client: AsyncClient
) -> None:
    admitted = await create_hierarchy(client, "A")
    other = await create_hierarchy(client, "B")
    engineer, _ = await create_scoped_user(client, "checked-eng")

    def record(session: Session, site_id: str | None, entity_type: str = "asset") -> AuditEntry:
        return record_audit(
            session,
            actor="checked-eng",
            entity_type=entity_type,
            entity_id="some-id",
            action="updated",
            site_id=site_id,
            before=None,
            after=None,
        )

    with app.state.session_factory() as session:
        access = SiteAccess(session, session.get_one(User, engineer["id"]))
        access.require_site(admitted["site"]["id"])
        entry = record(session, admitted["site"]["id"])
        assert (entry.scope, entry.resource_scope) == ("installation", _site(admitted["site"]))
        for site_id, entity_type in ((other["site"]["id"], "asset"), (None, "procedure")):
            with pytest.raises(RuntimeError, match="no check admitted"):
                record(session, site_id, entity_type)


async def test_a_route_that_forgets_its_check_writes_nothing(
    app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = await create_hierarchy(client, "A")
    before = await _trail(client, ACTOR)
    monkeypatch.setattr(SiteAccess, "require_site", lambda *_: None)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as unchecked:
        refused = await unchecked.post(
            "/api/v1/assets",
            json={
                "tag": "UPS-01",
                "name": "UPS",
                "asset_type": "ups",
                "criticality": "critical",
                "location_id": site["room"]["id"],
            },
            headers=ACTOR,
        )

    assert refused.status_code == 500
    assert await _trail(client, ACTOR) == before
    assert (await client.get("/api/v1/assets")).json()["total"] == 0


async def test_a_route_without_any_check_cannot_write_an_entry(app: FastAPI) -> None:
    """The session of a request starts with nothing admitted, before a check is set up."""
    sessions = get_session(Request({"type": "http", "app": app}))
    with pytest.raises(RuntimeError, match="no check admitted"):
        record_audit(
            next(sessions),
            actor="ada",
            entity_type="asset",
            entity_id="some-id",
            action="updated",
            site_id="some-site",
            before=None,
            after=None,
        )
    sessions.close()


def _the_asset(session: Session, tag: str = "UPS-01") -> Asset:
    return session.scalars(select(Asset).where(Asset.tag == tag)).one()


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A database with two sites, two assets on the first, and a grant on every site."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            user = User(username="ben", display_name="Ben", role="engineer", is_active=True)
            session.add(user)
            session.flush()
            session.add(SiteGrant(user_id=user.id, site_id=None))
            home = Location(kind="site", code="HOME", name="Home")
            session.add_all([home, Location(kind="site", code="AWAY", name="Away")])
            session.flush()
            home_id = home.id
            for tag in ("UPS-01", "UPS-02"):
                body = AssetCreate(
                    tag=tag,
                    name="UPS",
                    asset_type="ups",
                    criticality=AssetCriticality.CRITICAL,
                    location_id=home_id,
                )
                request_on(create_asset_endpoint, session, body)
        yield engine
    finally:
        engine.dispose()


def _bind(session: Session) -> object:
    members = [_the_asset(session, tag).id for tag in ("UPS-01", "UPS-02")]
    body = ConstraintCreate(
        kind=ConstraintKind.MUTUAL_EXCLUSIVE_MAINTENANCE, name="Pair", asset_ids=members
    )
    return request_on(create_constraint_endpoint, session, body)


def _retire(session: Session) -> object:
    constraint_id = session.scalars(select(Constraint.id)).one()
    return request_on(retire_constraint_endpoint, session, constraint_id)


def _move(session: Session) -> object:
    away = session.scalars(select(Location.id).where(Location.code == "AWAY")).one()
    body = AssetUpdate(location_id=away)
    return request_on(update_asset_endpoint, session, _the_asset(session).id, body)


@pytest.mark.parametrize(
    ("work", "writes", "action"),
    [
        pytest.param(_bind, "INSERT INTO constraints", "constraint_joined", id="create"),
        pytest.param(_retire, "INSERT INTO audit_entries", "constraint_retired", id="retire"),
    ],
)
def test_a_move_waits_for_a_constraint_that_names_the_asset(
    engine: Engine, work: Any, writes: str, action: str
) -> None:
    """The entry on the asset names the site where it was when the constraint changed."""
    if work is _retire:
        with Session(engine) as session:
            _bind(session)

    assert interleave(engine, work, writes, _move) == [None, None]

    with Session(engine) as session:
        home = session.scalars(select(Location.id).where(Location.code == "HOME")).one()
        entries = session.scalars(
            select(AuditEntry)
            .where(AuditEntry.entity_id == _the_asset(session).id)
            .order_by(AuditEntry.id)
        ).all()
        assert [entry.action for entry in entries][-3:] == [
            action,
            "transferred_out",
            "transferred_in",
        ]
        assert entries[-3].resource_scope == f"site:{home}"


def test_an_entry_without_a_resource_scope_is_refused(engine: Engine) -> None:
    """Whatever connects: the database asks for it, on both dialects."""
    insert = text(
        "INSERT INTO audit_entries (occurred_at, actor, entity_type, entity_id, action, scope)"
        " VALUES ('2026-01-02 00:00:00', 'mallory', 'asset', 'by-hand', 'updated', 'installation')"
    )
    with (
        pytest.raises(
            DatabaseError, match="audit_entries requires a resource scope on every new entry"
        ),
        engine.begin() as connection,
    ):
        connection.execute(insert)


def test_the_site_of_an_entry_cannot_be_changed(engine: Engine) -> None:
    with (
        pytest.raises(DatabaseError, match="audit_entries is append-only: UPDATE is not allowed"),
        engine.begin() as connection,
    ):
        connection.execute(text("UPDATE audit_entries SET resource_scope = 'installation'"))


def test_the_trail_indexes_are_built_for_the_read_predicate(engine: Engine) -> None:
    """One for the site of an entry, one for the older entries that have none."""
    indexes = {index["name"]: index for index in inspect(engine).get_indexes("audit_entries")}
    assert indexes["ix_audit_entries_resource_scope_id"]["column_names"] == ["resource_scope", "id"]
    assert indexes["ix_audit_entries_legacy_scope_id"]["column_names"] == ["scope", "id"]
    definition = (
        "SELECT sql FROM sqlite_master WHERE name = 'ix_audit_entries_legacy_scope_id'"
        if engine.dialect.name == "sqlite"
        else "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_audit_entries_legacy_scope_id'"
    )
    with engine.connect() as connection:
        assert "resource_scope IS NULL" in str(connection.scalar(text(definition)))
