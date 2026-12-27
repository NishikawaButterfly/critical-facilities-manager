"""Records of work stay on the site where the work happened.

An asset can move to another site. The orders, permits, incidents, tests and
punch items it leaves behind do not: the site that did the work goes on
reading and completing its own history, and the site that receives the asset
reads the asset and what is recorded from then on.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any, NamedTuple

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from cfm.api.assets import (
    create_asset_endpoint,
    transition_asset_endpoint,
    update_asset_endpoint,
)
from cfm.api.commissioning import (
    create_punch_item_endpoint as create_punch_item_from_test_endpoint,
)
from cfm.api.commissioning import create_test_endpoint
from cfm.api.incidents import create_corrective_order_endpoint, create_incident_endpoint
from cfm.api.maintenance import create_order_endpoint
from cfm.api.punch_items import create_punch_item_endpoint
from cfm.database import build_engine
from cfm.domain import (
    AssetCriticality,
    AssetStatus,
    CommissioningTestStatus,
    IncidentSeverity,
    IncidentStatus,
    MaintenanceOrderType,
    PunchItemCategory,
    PunchItemSeverity,
)
from cfm.migrate import upgrade_to_head
from cfm.models import (
    Asset,
    CommissioningTest,
    Incident,
    Location,
    MaintenanceOrder,
    PunchItem,
    SiteGrant,
    User,
)
from cfm.schemas import (
    AssetCreate,
    AssetTransition,
    AssetUpdate,
    CommissioningTestCreate,
    CommissioningTestPunchItem,
    IncidentCorrectiveOrder,
    IncidentCreate,
    MaintenanceOrderCreate,
    PunchItemCreate,
)

from .conftest import (
    ACTOR,
    APPROVER,
    Work,
    create_asset,
    create_commissioning_test,
    create_hierarchy,
    create_incident,
    create_order,
    create_permit,
    create_punch_item,
    create_scoped_user,
    interleave,
    request_on,
)

Headers = dict[str, str]

RECORDS = {
    "order": "maintenance-orders",
    "permit": "work-permits",
    "incident": "incidents",
    "test": "commissioning-tests",
    "punch_item": "punch-items",
}
"""The five kinds of record, by the name used below, and their paths."""


async def _post(client: AsyncClient, path: str, headers: Headers = ACTOR, **body: Any) -> Any:
    response = await client.post(f"/api/v1/{path}", json=body, headers=headers)
    assert response.status_code in {200, 201}, f"{path}: {response.text}"
    return response.json()


async def _attach(client: AsyncClient, kind: str, record: dict[str, Any]) -> None:
    """Attach a file of its own to a record, and keep the id of the file with it."""
    attached = await client.post(
        f"/api/v1/{RECORDS[kind]}/{record['id']}/evidence-files",
        files={"file": ("reading.txt", f"{kind} {record['id']}".encode(), "text/plain")},
        headers=ACTOR,
    )
    assert attached.status_code == 201, attached.text
    record["file"] = attached.json()["evidence_object"]["id"]


async def _finished_work(client: AsyncClient, asset_id: str) -> dict[str, dict[str, Any]]:
    """One record of each kind on the asset, with a file, and nothing left to do in any."""
    order = await create_order(client, asset_id)
    path = f"maintenance-orders/{order['id']}"
    await _attach(client, "order", order)
    await _post(client, f"{path}/schedule")
    permit = await create_permit(client, order["id"])
    await _attach(client, "permit", permit)
    await _post(client, f"work-permits/{permit['id']}/issue", APPROVER)
    await _post(client, f"{path}/start")
    await _post(client, f"work-permits/{permit['id']}/close", completion_note="Tools counted out.")
    await _post(client, f"{path}/complete", completion_notes="Filters changed.")
    incident = await create_incident(client, asset_id)
    await _post(client, f"incidents/{incident['id']}/start-investigation")
    await _post(client, f"incidents/{incident['id']}/resolve", resolution_notes="Loose wire.")
    test = await create_commissioning_test(client, asset_id)
    await _attach(client, "test", test)
    await _post(
        client,
        f"commissioning-tests/{test['id']}/fail",
        witness="test-witness",
        evidence_note="Transfer took 14 ms.",
    )
    item = await create_punch_item(client, asset_id=asset_id)
    await _attach(client, "punch_item", item)
    await _post(client, f"punch-items/{item['id']}/start")
    await _post(client, f"punch-items/{item['id']}/close", APPROVER, closing_note="Guard fitted.")
    return {
        "order": order,
        "permit": permit,
        "incident": incident,
        "test": test,
        "punch_item": item,
    }


async def _move(client: AsyncClient, asset_id: str, location_id: str) -> None:
    moved = await client.patch(
        f"/api/v1/assets/{asset_id}", json={"location_id": location_id}, headers=ACTOR
    )
    assert moved.status_code == 200, moved.text


class Moved(NamedTuple):
    """An asset that went from one site to another, with work done on each."""

    asset: dict[str, Any]
    old_site: str
    new_site: str
    before: dict[str, dict[str, Any]]
    after: dict[str, dict[str, Any]]


@pytest.fixture
async def moved(client: AsyncClient) -> Moved:
    old, new = await create_hierarchy(client, "OLD"), await create_hierarchy(client, "NEW")
    asset = await create_asset(client, old["room"]["id"])
    before = await _finished_work(client, asset["id"])
    await _move(client, asset["id"], new["room"]["id"])
    after = await _finished_work(client, asset["id"])
    return Moved(asset, old["site"]["id"], new["site"]["id"], before, after)


@pytest.mark.anyio
@pytest.mark.parametrize("kind", RECORDS)
async def test_each_site_reads_the_work_that_was_done_on_it(
    client: AsyncClient, moved: Moved, kind: str
) -> None:
    """In lists, in totals, by id, and with the file attached to it."""
    old, new = moved.before[kind], moved.after[kind]
    readers = {
        (moved.old_site,): [old],
        (moved.new_site,): [new],
        (moved.old_site, moved.new_site): [old, new],
    }
    for number, (sites, readable) in enumerate(readers.items()):
        _, reader = await create_scoped_user(client, f"reader-{number}", site_ids=[*sites])
        listed = (await client.get(f"/api/v1/{RECORDS[kind]}", headers=reader)).json()
        assert {record["id"] for record in listed["items"]} == {record["id"] for record in readable}
        assert listed["total"] == len(readable)
        for record in (old, new):
            paths = [f"{RECORDS[kind]}/{record['id']}"]
            if kind != "incident":  # The one kind that takes no files.
                paths += [
                    f"{RECORDS[kind]}/{record['id']}/evidence-files",
                    f"evidence-objects/{record['file']}",
                    f"evidence-objects/{record['file']}/content",
                ]
            for path in paths:
                answer = await client.get(f"/api/v1/{path}", headers=reader)
                assert answer.status_code == (200 if record in readable else 404), path
        asset = await client.get(f"/api/v1/assets/{moved.asset['id']}", headers=reader)
        assert asset.status_code == (200 if moved.new_site in sites else 404)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "step", "body"),
    [
        ("order", "cancel", {}),
        ("permit", "revoke", {}),
        ("incident", "dismiss", {}),
        ("test", "evidence", {"note": "Repeated without load."}),
        ("punch_item", "start", {}),
    ],
    ids=RECORDS,
)
async def test_only_its_own_site_reaches_a_record_to_write_on_it(
    client: AsyncClient, moved: Moved, kind: str, step: str, body: dict[str, str]
) -> None:
    """Its site is told that the record is finished. The site of the asset, that there is none."""
    path = f"/api/v1/{RECORDS[kind]}/{moved.before[kind]['id']}/{step}"
    for site_id, status in ((moved.old_site, 409), (moved.new_site, 404)):
        _, engineer = await create_scoped_user(client, f"engineer-{status}", site_ids=[site_id])
        answer = await client.post(path, json=body, headers=engineer)
        assert answer.status_code == status, answer.text


@pytest.mark.anyio
async def test_every_record_says_which_site_it_belongs_to(
    client: AsyncClient, moved: Moved
) -> None:
    for records, site_id in ((moved.before, moved.old_site), (moved.after, moved.new_site)):
        for kind, record in records.items():
            assert record["site_id"] == site_id, kind
            stored = await client.get(f"/api/v1/{RECORDS[kind]}/{record['id']}")
            assert stored.json()["site_id"] == site_id, kind


@pytest.mark.anyio
async def test_a_record_made_from_another_one_belongs_to_the_same_site(client: AsyncClient) -> None:
    site = await create_hierarchy(client)
    asset = await create_asset(client, site["room"]["id"])
    incident = await create_incident(client, asset["id"])
    order = await _post(
        client, f"incidents/{incident['id']}/corrective-order", due_date="2026-09-01"
    )
    test = await create_commissioning_test(client, asset["id"])
    await _post(
        client,
        f"commissioning-tests/{test['id']}/fail",
        witness="test-witness",
        evidence_note="Transfer took 14 ms.",
    )
    from_test = await _post(
        client,
        f"commissioning-tests/{test['id']}/punch-item",
        category="defect",
        severity="major",
    )
    in_a_room = await create_punch_item(client, location_id=site["room"]["id"])
    for record in (order, from_test, in_a_room):
        assert record["site_id"] == site["site"]["id"]


OPEN_WORK = {
    "draft order": ("maintenance orders: 1", ()),
    "scheduled order": ("maintenance orders: 1", ("schedule",)),
    "started order": ("maintenance orders: 1", ("schedule", "start")),
    "open incident": ("incidents: 1", ()),
    "investigated incident": ("incidents: 1", ("start-investigation",)),
    "pending test": ("commissioning tests: 1", ()),
    "open punch item": ("punch items: 1", ()),
    "started punch item": ("punch items: 1", ("start",)),
}
"""Work that is not finished: what the refusal says of it, and how it gets there."""


async def _assert_the_asset_cannot_leave(client: AsyncClient, asset_id: str, counted: str) -> None:
    elsewhere = await create_hierarchy(client, "ELSEWHERE")
    before = (await client.get(f"/api/v1/assets/{asset_id}")).json()
    trail = f"/api/v1/audit-entries?entity_id={asset_id}"
    entries = (await client.get(trail)).json()["total"]
    refused = await client.patch(
        f"/api/v1/assets/{asset_id}",
        json={"location_id": elsewhere["room"]["id"], "name": "Renamed on the way"},
        headers=ACTOR,
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error_code"] == "asset.has_open_work"
    assert f"({counted})" in refused.json()["detail"]
    assert (await client.get(f"/api/v1/assets/{asset_id}")).json() == before
    assert (await client.get(trail)).json()["total"] == entries


ON_AN_ASSET = {
    "order": (create_order, "maintenance-orders"),
    "incident": (create_incident, "incidents"),
    "test": (create_commissioning_test, "commissioning-tests"),
    "item": (lambda client, asset: create_punch_item(client, asset_id=asset), "punch-items"),
}
"""How a record of each kind is opened on an asset, and the path of its kind."""


@pytest.mark.anyio
@pytest.mark.parametrize("work", OPEN_WORK)
async def test_an_asset_with_open_work_stays_on_its_site(client: AsyncClient, work: str) -> None:
    site = await create_hierarchy(client)
    asset = await create_asset(client, site["room"]["id"])
    create, path = ON_AN_ASSET[work.rsplit(" ", 1)[1]]
    record = await create(client, asset["id"])
    counted, steps = OPEN_WORK[work]
    for step in steps:
        await _post(client, f"{path}/{record['id']}/{step}")
    await _assert_the_asset_cannot_leave(client, asset["id"], counted)


@pytest.mark.anyio
async def test_a_permit_holds_the_asset_of_its_order(app: FastAPI, client: AsyncClient) -> None:
    """While it is requested for work still to do, and for as long as it is issued."""
    site = await create_hierarchy(client)
    asset = await create_asset(client, site["room"]["id"])
    order = await create_order(client, asset["id"])
    path = f"maintenance-orders/{order['id']}"
    await _post(client, f"{path}/schedule")
    first = await create_permit(client, order["id"])
    second = await create_permit(client, order["id"])
    # What was asked for and not granted holds nothing.
    third, fourth = [await create_permit(client, order["id"]) for _ in range(2)]
    await _post(client, f"work-permits/{third['id']}/withdraw", reason="Raised twice.")
    await _post(client, f"work-permits/{fourth['id']}/decline", APPROVER, reason="No.")
    await _assert_the_asset_cannot_leave(
        client, asset["id"], "maintenance orders: 1, work permits: 2"
    )
    await _post(client, f"work-permits/{first['id']}/issue", APPROVER)
    # Release 0.3.2 and older left it issued when the order was cancelled.
    with app.state.session_factory() as session:
        session.get_one(MaintenanceOrder, order["id"]).status = "cancelled"
        session.commit()
    # The second one is still requested, for an order that is over.
    there = await create_hierarchy(client, "THERE")
    refused = await client.patch(
        f"/api/v1/assets/{asset['id']}", json={"location_id": there["room"]["id"]}, headers=ACTOR
    )
    assert "(work permits: 1)" in refused.json()["detail"], refused.text
    await _post(client, f"work-permits/{first['id']}/revoke", APPROVER)
    await _move(client, asset["id"], there["room"]["id"])
    # Nor can its site still issue it.
    late = await client.post(f"/api/v1/work-permits/{second['id']}/issue", headers=APPROVER)
    assert late.status_code == 409, late.text


@pytest.mark.anyio
async def test_open_work_does_not_hold_an_asset_within_its_site(client: AsyncClient) -> None:
    site = await create_hierarchy(client)
    asset = await create_asset(client, site["room"]["id"])
    order = await create_order(client, asset["id"])
    await _move(client, asset["id"], site["floor"]["id"])
    stored = (await client.get(f"/api/v1/maintenance-orders/{order['id']}")).json()
    assert stored["site_id"] == site["site"]["id"]


@pytest.mark.anyio
async def test_a_test_opens_no_punch_item_once_its_asset_has_left(
    client: AsyncClient, moved: Moved
) -> None:
    """The defect would be recorded on one site and the equipment stand on another."""
    test_id = moved.before["test"]["id"]
    body = {"category": "defect", "severity": "major"}
    both = [moved.old_site, moved.new_site]
    for name, sites in (("old-only", [moved.old_site]), ("both", both)):
        _, engineer = await create_scoped_user(client, name, site_ids=sites)
        refused = await client.post(
            f"/api/v1/commissioning-tests/{test_id}/punch-item", json=body, headers=engineer
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["error_code"] == "commissioning_test.asset_moved"
        # Who reads the old site is not told where the asset went.
        assert moved.new_site not in refused.text
        assert moved.asset["id"] not in refused.text


HOW_IT_ENDS: dict[str, list[tuple[str, Headers, dict[str, str]]]] = {
    "order": [("cancel", ACTOR, {})],
    "incident": [("start-investigation", ACTOR, {}), ("dismiss", ACTOR, {})],
    "test": [("fail", ACTOR, {"witness": "test-witness", "evidence_note": "Took 14 ms."})],
    "item": [("start", ACTOR, {}), ("close", APPROVER, {"closing_note": "Guard fitted."})],
}
"""The steps that finish a record of each kind."""


@pytest.mark.anyio
@pytest.mark.parametrize("kind", HOW_IT_ENDS)
async def test_a_site_with_records_cannot_be_deleted(client: AsyncClient, kind: str) -> None:
    """Not even an empty one that its last asset has left. One record of any kind is enough."""
    old, new = await create_hierarchy(client, "OLD"), await create_hierarchy(client, "NEW")
    asset = await create_asset(client, old["site"]["id"])
    create, path = ON_AN_ASSET[kind]
    record = await create(client, asset["id"])
    for step, headers, body in HOW_IT_ENDS[kind]:
        await _post(client, f"{path}/{record['id']}/{step}", headers, **body)
    await _move(client, asset["id"], new["room"]["id"])
    for level in ("room", "floor", "building"):
        gone = await client.delete(f"/api/v1/locations/{old[level]['id']}", headers=ACTOR)
        assert gone.status_code == 204, gone.text
    refused = await client.delete(f"/api/v1/locations/{old['site']['id']}", headers=ACTOR)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error_code"] == "location.has_records"


# Two requests at once. Each has a session of its own on one database, and the
# first is stopped just before it writes.


def _location(session: Session, code: str) -> Location:
    return session.scalars(select(Location).where(Location.code == code)).one()


def _the_asset(session: Session) -> str:
    return session.scalars(select(Asset.id)).one()


def _move_to(code: str) -> Work:
    def move(session: Session) -> object:
        destination = AssetUpdate(location_id=_location(session, code).id)
        return request_on(update_asset_endpoint, session, _the_asset(session), destination)

    return move


def _open_order(session: Session) -> object:
    order = MaintenanceOrderCreate(
        order_type=MaintenanceOrderType.PREVENTIVE,
        asset_id=_the_asset(session),
        title="Quarterly inspection",
        due_date=date(2026, 9, 1),
    )
    return request_on(create_order_endpoint, session, order)


def _open_incident(session: Session) -> object:
    incident = IncidentCreate(
        asset_id=_the_asset(session), severity=IncidentSeverity.HIGH, title="Tripped"
    )
    return request_on(create_incident_endpoint, session, incident)


def _open_test(session: Session) -> object:
    test = CommissioningTestCreate(
        asset_id=_the_asset(session), title="Load transfer", planned_date=date(2026, 8, 20)
    )
    return request_on(create_test_endpoint, session, test)


def _open_punch_item(session: Session) -> object:
    item = PunchItemCreate(
        asset_id=_the_asset(session),
        category=PunchItemCategory.DEFECT,
        severity=PunchItemSeverity.MAJOR,
        title="Fan guard missing",
    )
    return request_on(create_punch_item_endpoint, session, item)


NEW_WORK = {
    MaintenanceOrder: _open_order,
    Incident: _open_incident,
    CommissioningTest: _open_test,
    PunchItem: _open_punch_item,
}
"""What can be opened on an asset, by the record that it makes."""

MOVES = "UPDATE assets SET location_id"
"""How the statement that moves an asset starts."""


def _locks(engine: Engine) -> str:
    """How the statement starts with which a request locks an asset."""
    return "UPDATE assets SET id" if engine.dialect.name == "sqlite" else "SELECT assets"


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A database with two sites, an asset on the first, and a grant on every site."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            user = User(username="ben", display_name="Ben", role="engineer", is_active=True)
            session.add(user)
            session.flush()
            session.add(SiteGrant(user_id=user.id, site_id=None))
            for code in ("HOME", "AWAY"):
                session.add(Location(kind="site", code=code, name=f"Campus {code}"))
            session.flush()
            home = _location(session, "HOME").id
            session.add(Location(kind="building", code="HOME-B1", name="B1", parent_id=home))
            asset = AssetCreate(
                tag="UPS-01",
                name="UPS",
                asset_type="ups",
                criticality=AssetCriticality.CRITICAL,
                location_id=home,
            )
            request_on(create_asset_endpoint, session, asset)
        yield engine
    finally:
        engine.dispose()


def _sites(engine: Engine, record: Any) -> tuple[str, list[str]]:
    """The code of the site the asset stands on, and of those of the records of one kind."""
    with Session(engine) as session:
        codes = {location.id: location.code for location in session.scalars(select(Location))}
        asset = session.scalars(select(Asset)).one()
        stands_in = session.get_one(Location, asset.location_id)
        assert asset.site_id == (stands_in.parent_id or stands_in.id)
        records = session.scalars(select(record.site_id)).all()
        return codes[asset.site_id], [codes[site_id] for site_id in records]


@pytest.mark.parametrize("record", NEW_WORK, ids=lambda model: model.__tablename__)
def test_a_move_waits_for_work_being_opened(engine: Engine, record: Any) -> None:
    writes = f"INSERT INTO {record.__tablename__}"
    refusals = interleave(engine, NEW_WORK[record], writes, _move_to("AWAY"))
    assert refusals == [None, "asset.has_open_work"]
    assert _sites(engine, record) == ("HOME", ["HOME"])


@pytest.mark.parametrize("record", NEW_WORK, ids=lambda model: model.__tablename__)
def test_new_work_waits_for_a_move_under_way(engine: Engine, record: Any) -> None:
    refusals = interleave(engine, _move_to("AWAY"), MOVES, NEW_WORK[record])
    assert refusals == [None, None]
    assert _sites(engine, record) == ("AWAY", ["AWAY"])


@pytest.mark.parametrize(
    ("first", "second", "ends_on"), [("HOME-B1", "AWAY", "AWAY"), ("AWAY", "HOME-B1", "HOME")]
)
def test_two_moves_at_once_leave_the_asset_on_one_site(
    engine: Engine, first: str, second: str, ends_on: str
) -> None:
    """One within the site and one to another. The asset ends where the second takes it."""
    refusals = interleave(engine, _move_to(first), MOVES, _move_to(second))
    assert refusals == [None, None]
    assert _sites(engine, MaintenanceOrder) == (ends_on, [])


def test_a_status_change_waits_for_a_move_under_way(engine: Engine) -> None:
    """By then the asset is on a site that the engineer has no grant on."""
    with Session(engine) as session:
        kim = User(username="kim", display_name="Kim", role="engineer", is_active=True)
        session.add(kim)
        session.flush()
        session.add(SiteGrant(user_id=kim.id, site_id=_location(session, "HOME").id))
        session.commit()

    def install(session: Session) -> object:
        body = AssetTransition(to_status=AssetStatus.INSTALLED)
        return request_on(
            transition_asset_endpoint, session, _the_asset(session), body, username="kim"
        )

    refusals = interleave(engine, _move_to("AWAY"), MOVES, install)
    assert refusals == [None, "asset.not_found"]
    with Session(engine) as session:
        assert session.scalars(select(Asset.status)).one() == AssetStatus.PLANNED.value


def _correct(session: Session) -> object:
    incident_id = session.scalars(select(Incident.id)).one()
    body = IncidentCorrectiveOrder(due_date=date(2026, 9, 1))
    return request_on(create_corrective_order_endpoint, session, incident_id, body)


def _dismiss_and_move(session: Session) -> object:
    """An open incident holds its asset. Once it is over, a corrective order has to."""
    session.scalars(select(Incident)).one().status = IncidentStatus.DISMISSED.value
    session.commit()
    return _move_to("AWAY")(session)


def test_a_move_waits_for_a_corrective_order(engine: Engine) -> None:
    with Session(engine) as session:
        _open_incident(session)
    refusals = interleave(engine, _correct, "INSERT INTO maintenance_orders", _dismiss_and_move)
    assert refusals == [None, "asset.has_open_work"]
    assert _sites(engine, MaintenanceOrder) == ("HOME", ["HOME"])


def test_a_corrective_order_waits_for_a_move_under_way(engine: Engine) -> None:
    with Session(engine) as session:
        _open_incident(session)
    refusals = interleave(engine, _dismiss_and_move, MOVES, _correct)
    assert refusals == [None, "incident.not_active"]
    assert _sites(engine, MaintenanceOrder) == ("AWAY", [])


def test_a_corrective_order_sees_what_happened_before_it_got_the_lock(engine: Engine) -> None:
    """The incident was open when the request read it."""
    with Session(engine) as session:
        _open_incident(session)
    refusals = interleave(engine, _correct, _locks(engine), _dismiss_and_move)
    assert refusals == ["incident.not_active", None]
    assert _sites(engine, MaintenanceOrder) == ("AWAY", [])


def _open_punch_item_from_a_test(session: Session) -> object:
    test_id = session.scalars(select(CommissioningTest.id)).one()
    body = CommissioningTestPunchItem(severity=PunchItemSeverity.MAJOR)
    return request_on(create_punch_item_from_test_endpoint, session, test_id, body)


@pytest.fixture
def failed_test(engine: Engine) -> None:
    with Session(engine) as session:
        _open_test(session)
        failed = CommissioningTestStatus.FAILED.value
        session.scalars(select(CommissioningTest)).one().status = failed
        session.commit()


@pytest.mark.usefixtures("failed_test")
def test_a_move_waits_for_a_punch_item_from_a_failed_test(engine: Engine) -> None:
    writes = "INSERT INTO punch_items"
    refusals = interleave(engine, _open_punch_item_from_a_test, writes, _move_to("AWAY"))
    assert refusals == [None, "asset.has_open_work"]
    assert _sites(engine, PunchItem) == ("HOME", ["HOME"])


@pytest.mark.usefixtures("failed_test")
def test_a_punch_item_from_a_failed_test_waits_for_a_move_under_way(engine: Engine) -> None:
    refusals = interleave(engine, _move_to("AWAY"), MOVES, _open_punch_item_from_a_test)
    assert refusals == [None, "commissioning_test.asset_moved"]
    assert _sites(engine, PunchItem) == ("AWAY", [])


@pytest.mark.usefixtures("failed_test")
def test_a_failed_test_sees_the_punch_item_opened_before_it_got_the_lock(engine: Engine) -> None:
    """Two requests for the same test. Both read it before either wrote."""
    again = _open_punch_item_from_a_test
    refusals = interleave(engine, _open_punch_item_from_a_test, _locks(engine), again)
    assert refusals == ["commissioning_test.punch_item_exists", None]
    assert _sites(engine, PunchItem) == ("HOME", ["HOME"])
