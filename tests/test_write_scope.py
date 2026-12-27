"""A write on a record the caller cannot read answers as if it did not exist.

A read outside the caller's grants gets the 404 of a missing id. A write that
got anything else would tell the two apart, and so would a reference to such a
record in the body of a request. Every write route is listed here with what it
writes on, and a route that is not listed fails the suite.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete

from cfm.authz import SiteAccess
from cfm.errors import PermissionDeniedError
from cfm.models import Location, User

from .conftest import (
    ADMIN,
    create_hierarchy,
    create_location,
    create_punch_item,
    create_scoped_user,
    populate_site,
    without_identifier,
)

pytestmark = pytest.mark.anyio

NOTE = {"files": {"file": ("reading.txt", b"insulation resistance 220 MOhm", "text/plain")}}


class Write(NamedTuple):
    """A write on the record that the URL names."""

    record: str
    """The record of a populated site whose id goes into the path."""
    not_found: str
    body: dict[str, Any] | None = None


ON_A_RECORD: dict[str, Write] = {
    "PATCH /api/v1/locations/{location_id}": Write(
        "room", "location.not_found", {"json": {"name": "Renamed"}}
    ),
    "DELETE /api/v1/locations/{location_id}": Write("room", "location.not_found"),
    "PATCH /api/v1/assets/{asset_id}": Write(
        "asset", "asset.not_found", {"json": {"name": "Renamed"}}
    ),
    "POST /api/v1/assets/{asset_id}/transition": Write(
        "asset", "asset.not_found", {"json": {"to_status": "decommissioned"}}
    ),
    "PATCH /api/v1/maintenance-orders/{order_id}": Write(
        "order", "maintenance_order.not_found", {"json": {"title": "Renamed"}}
    ),
    "POST /api/v1/maintenance-orders/{order_id}/schedule": Write(
        "order", "maintenance_order.not_found"
    ),
    "POST /api/v1/maintenance-orders/{order_id}/start": Write(
        "order", "maintenance_order.not_found"
    ),
    "POST /api/v1/maintenance-orders/{order_id}/complete": Write(
        "order", "maintenance_order.not_found", {"json": {"completion_notes": "Done."}}
    ),
    "POST /api/v1/maintenance-orders/{order_id}/cancel": Write(
        "order", "maintenance_order.not_found"
    ),
    "POST /api/v1/maintenance-orders/{order_id}/evidence-files": Write(
        "order", "maintenance_order.not_found", NOTE
    ),
    "POST /api/v1/work-permits/{permit_id}/issue": Write("permit", "work_permit.not_found"),
    "POST /api/v1/work-permits/{permit_id}/close": Write(
        "permit", "work_permit.not_found", {"json": {"completion_note": "Done."}}
    ),
    "POST /api/v1/work-permits/{permit_id}/revoke": Write("permit", "work_permit.not_found"),
    "POST /api/v1/work-permits/{permit_id}/withdraw": Write(
        "permit", "work_permit.not_found", {"json": {"reason": "Raised twice."}}
    ),
    "POST /api/v1/work-permits/{permit_id}/decline": Write(
        "permit", "work_permit.not_found", {"json": {"reason": "Raised twice."}}
    ),
    "POST /api/v1/work-permits/{permit_id}/evidence-files": Write(
        "permit", "work_permit.not_found", NOTE
    ),
    "POST /api/v1/incidents/{incident_id}/start-investigation": Write(
        "incident", "incident.not_found"
    ),
    "POST /api/v1/incidents/{incident_id}/resolve": Write(
        "incident", "incident.not_found", {"json": {"resolution_notes": "Fixed."}}
    ),
    "POST /api/v1/incidents/{incident_id}/dismiss": Write("incident", "incident.not_found"),
    "POST /api/v1/incidents/{incident_id}/corrective-order": Write(
        "incident", "incident.not_found", {"json": {"due_date": "2026-12-01"}}
    ),
    "POST /api/v1/commissioning-tests/{test_id}/evidence": Write(
        "test", "commissioning_test.not_found", {"json": {"note": "Done."}}
    ),
    "POST /api/v1/commissioning-tests/{test_id}/pass": Write(
        "test", "commissioning_test.not_found", {"json": {"witness": "test-witness"}}
    ),
    "POST /api/v1/commissioning-tests/{test_id}/fail": Write(
        "test", "commissioning_test.not_found", {"json": {"witness": "test-witness"}}
    ),
    "POST /api/v1/commissioning-tests/{test_id}/punch-item": Write(
        "test", "commissioning_test.not_found", {"json": {"severity": "minor"}}
    ),
    "POST /api/v1/commissioning-tests/{test_id}/evidence-files": Write(
        "test", "commissioning_test.not_found", NOTE
    ),
    "POST /api/v1/punch-items/{punch_item_id}/start": Write("punch_item", "punch_item.not_found"),
    "POST /api/v1/punch-items/{punch_item_id}/close": Write(
        "punch_item", "punch_item.not_found", {"json": {"closing_note": "Done."}}
    ),
    "POST /api/v1/punch-items/{punch_item_id}/evidence-files": Write(
        "punch_item", "punch_item.not_found", NOTE
    ),
}


class Reference(NamedTuple):
    """A record that the body of a request names."""

    route: str
    field: str
    record: str
    """The record of a populated site whose id goes into the field."""
    not_found: str
    rest: dict[str, Any]


REFERENCES = (
    Reference(
        "POST /api/v1/locations",
        "parent_id",
        "floor",
        "location.parent_not_found",
        {"kind": "room", "code": "L1-EL", "name": "Switchroom"},
    ),
    Reference(
        "POST /api/v1/assets",
        "location_id",
        "room",
        "asset.location_not_found",
        {"tag": "UPS-X-02", "name": "UPS 2", "asset_type": "ups", "criticality": "critical"},
    ),
    Reference(
        "PATCH /api/v1/assets/{asset_id}", "location_id", "room", "asset.location_not_found", {}
    ),
    Reference(
        "POST /api/v1/maintenance-orders",
        "asset_id",
        "asset",
        "maintenance_order.asset_not_found",
        {"order_type": "preventive", "title": "Battery check", "due_date": "2026-12-01"},
    ),
    Reference(
        "POST /api/v1/work-permits",
        "order_id",
        "order",
        "work_permit.order_not_found",
        {"scope": "Isolate the output breaker."},
    ),
    Reference(
        "POST /api/v1/incidents",
        "asset_id",
        "asset",
        "incident.asset_not_found",
        {"severity": "high", "title": "Fault alarm"},
    ),
    Reference(
        "POST /api/v1/commissioning-tests",
        "asset_id",
        "asset",
        "commissioning_test.asset_not_found",
        {"title": "Load test", "planned_date": "2026-12-01"},
    ),
    Reference(
        "POST /api/v1/punch-items",
        "asset_id",
        "asset",
        "punch_item.asset_not_found",
        {"category": "defect", "severity": "minor", "title": "Loose cover"},
    ),
    Reference(
        "POST /api/v1/punch-items",
        "location_id",
        "room",
        "punch_item.location_not_found",
        {"category": "defect", "severity": "minor", "title": "Loose cover"},
    ),
)

ON_THE_INSTALLATION = {
    "POST /api/v1/procedures",
    "PATCH /api/v1/procedures/{procedure_id}",
    "POST /api/v1/procedures/{procedure_id}/approve",
    "POST /api/v1/procedures/{procedure_id}/retire",
    "POST /api/v1/procedures/{procedure_id}/new-version",
    "POST /api/v1/constraints",
    "POST /api/v1/constraints/{constraint_id}/retire",
}
"""Writes on what belongs to no single site: they take an installation-wide grant."""

ON_ACCOUNTS = {
    "POST /api/v1/users",
    "POST /api/v1/users/{user_id}/deactivate",
    "POST /api/v1/users/{user_id}/site-grants",
    "DELETE /api/v1/users/{user_id}/site-grants/{grant_id}",
    "POST /api/v1/users/{user_id}/tokens",
    "POST /api/v1/users/{user_id}/tokens/{token_id}/revoke",
}
"""Writes on accounts: they take the admin role, and no grant matters."""


async def test_every_write_route_is_listed(app: FastAPI) -> None:
    routes = {
        f"{method.upper()} {path}"
        for path, operations in app.openapi()["paths"].items()
        for method in operations
        if method != "get"
    }
    creations = {reference.route for reference in REFERENCES}
    assert routes == {*ON_A_RECORD, *creations, *ON_THE_INSTALLATION, *ON_ACCOUNTS}


async def told(
    client: AsyncClient, headers: dict[str, str], route: str, identifier: str, body: dict[str, Any]
) -> tuple[int, dict[str, str], dict[str, Any]]:
    """What a request is answered, once the id that the caller sent is blanked out."""
    method, path = route.split(" ")
    response = await client.request(
        method, re.sub(r"\{\w+\}", identifier, path), headers=headers, **body
    )
    return (
        response.status_code,
        dict(response.headers),
        without_identifier(response.json(), identifier),
    )


async def stored(client: AsyncClient) -> dict[str, Any]:
    """Every record that belongs to a site, and the length of the audit trail."""
    held: dict[str, Any] = {}
    for name in (
        "locations",
        "assets",
        "maintenance-orders",
        "work-permits",
        "incidents",
        "commissioning-tests",
        "punch-items",
    ):
        page = await client.get(f"/api/v1/{name}", params={"limit": 200}, headers=ADMIN)
        held[name] = page.json()["items"]
    trail = await client.get("/api/v1/audit-entries", params={"limit": 1}, headers=ADMIN)
    held["audit-entries"] = trail.json()["total"]
    return held


@pytest.mark.parametrize("role", ["viewer", "engineer", "admin"])
async def test_a_write_on_an_unreadable_record_answers_like_a_missing_one(
    client: AsyncClient, role: str
) -> None:
    own = await populate_site(client, "A")
    hidden = await populate_site(client, "B")
    _, caller = await create_scoped_user(
        client, f"writing-{role}", role=role, site_ids=[own["site"]["id"]]
    )
    before = await stored(client)

    answers, expected = {}, {}
    for route, write in ON_A_RECORD.items():
        body = write.body or {}
        answers[route] = await told(client, caller, route, hidden[write.record]["id"], body)
        expected[route] = await told(client, caller, route, str(uuid4()), body)

    assert answers == expected
    for route, (status, _, problem) in expected.items():
        # A viewer is refused for the role, before anything is looked up.
        assert (status, problem["error_code"]) == (
            (403, "auth.forbidden") if role == "viewer" else (404, ON_A_RECORD[route].not_found)
        )
    assert await stored(client) == before


@pytest.mark.parametrize("role", ["viewer", "engineer", "admin"])
async def test_a_reference_to_an_unreadable_record_answers_like_a_missing_one(
    client: AsyncClient, role: str
) -> None:
    own = await populate_site(client, "A")
    hidden = await populate_site(client, "B")
    _, caller = await create_scoped_user(
        client, f"naming-{role}", role=role, site_ids=[own["site"]["id"]]
    )
    before = await stored(client)

    answers, expected = {}, {}
    for route, field, record, _, rest in REFERENCES:
        # The path of a move names the caller's own asset.
        path = route.replace("{asset_id}", own["asset"]["id"])
        for told_of, identifier in (
            (answers, hidden[record]["id"]),
            (expected, str(uuid4())),
        ):
            body = {"json": {**rest, field: identifier}}
            told_of[route, field] = await told(client, caller, path, identifier, body)

    assert answers == expected
    for reference in REFERENCES:
        status, _, problem = expected[reference.route, reference.field]
        assert (status, problem["error_code"]) == (
            (403, "auth.forbidden") if role == "viewer" else (422, reference.not_found)
        )
    assert await stored(client) == before


async def test_a_punch_item_that_names_both_scopes_is_refused_before_any_lookup(
    client: AsyncClient,
) -> None:
    own = await populate_site(client, "A")
    hidden = await populate_site(client, "B")
    _, caller = await create_scoped_user(client, "naming-both", site_ids=[own["site"]["id"]])
    unknown = {"asset": {"id": str(uuid4())}, "room": {"id": str(uuid4())}}

    answers = []
    for site in (own, hidden, unknown):
        body = {
            "category": "defect",
            "severity": "minor",
            "title": "Loose cover",
            "asset_id": site["asset"]["id"],
            "location_id": site["room"]["id"],
        }
        response = await client.post("/api/v1/punch-items", json=body, headers=caller)
        answers.append((response.status_code, response.json()))

    assert answers == [answers[0]] * 3
    assert answers[0][0] == 422
    assert answers[0][1]["error_code"] == "punch_item.exactly_one_scope"


async def test_a_site_that_names_a_parent_is_refused_before_any_lookup(
    client: AsyncClient,
) -> None:
    own = await create_hierarchy(client, "A")
    for parent_id in (own["site"]["id"], str(uuid4())):
        body = {"kind": "site", "code": "CAMP-X", "name": "Campus X", "parent_id": parent_id}
        refused = await client.post("/api/v1/locations", json=body)
        assert refused.status_code == 422, refused.text
        assert refused.json()["error_code"] == "location.invalid_parent_kind"


async def test_a_grant_on_what_is_not_a_site_prints_nothing_of_it(client: AsyncClient) -> None:
    """An administrator can grant any site, so the answer tells that the location exists."""
    own = await populate_site(client, "A")
    building = (await populate_site(client, "B"))["building"]
    admin, caller = await create_scoped_user(
        client, "granting-admin", role="admin", site_ids=[own["site"]["id"]]
    )
    account = {"username": "new-eng", "display_name": "New Engineer", "role": "engineer"}
    for path, body in (
        (f"/api/v1/users/{admin['id']}/site-grants", {"site_id": building["id"]}),
        ("/api/v1/users", {**account, "site_ids": [building["id"]]}),
    ):
        refused = await client.post(path, json=body, headers=caller)
        assert refused.status_code == 422, refused.text
        assert refused.json()["error_code"] == "site_grant.not_a_site"
        assert building["code"] not in refused.text


async def test_a_site_itself_takes_an_installation_wide_grant(client: AsyncClient) -> None:
    own = await populate_site(client, "A")
    hidden = await populate_site(client, "B")
    _, caller = await create_scoped_user(client, "renaming-eng", site_ids=[own["site"]["id"]])
    path = f"/api/v1/locations/{own['site']['id']}"

    # The code of another site is not something to find out by trying it.
    for body in ({"name": "Renamed"}, {"code": hidden["site"]["code"]}):
        refused = await client.patch(path, json=body, headers=caller)
        assert refused.status_code == 403, refused.text
        assert refused.json()["error_code"] == "auth.scope_forbidden"
    refused = await client.delete(path, headers=caller)
    assert refused.status_code == 403, refused.text

    # What stands on the site is within the grant, and a site that the caller
    # cannot read is as missing as anything else on it.
    building = f"/api/v1/locations/{own['building']['id']}"
    renamed = await client.patch(building, json={"name": "Renamed"}, headers=caller)
    assert renamed.status_code == 200, renamed.text
    for send_write in (client.patch, client.delete):
        body = {"json": {"name": "Renamed"}} if send_write == client.patch else {}
        missing = await send_write(
            f"/api/v1/locations/{hidden['site']['id']}", headers=caller, **body
        )
        assert missing.status_code == 404, missing.text

    renamed = await client.patch(path, json={"name": "Renamed"})
    assert renamed.status_code == 200, renamed.text


async def test_the_site_check_names_no_site(app: FastAPI, client: AsyncClient) -> None:
    """The check behind the read filter, for a route that forgets the filter."""
    own = await populate_site(client, "A")
    hidden = await populate_site(client, "B")
    scoped, _ = await create_scoped_user(client, "checked-eng", site_ids=[own["site"]["id"]])

    with app.state.session_factory() as session:
        access = SiteAccess(session, session.get_one(User, scoped["id"]))
        access.require_site(own["site"]["id"])
        with pytest.raises(PermissionDeniedError) as refusal:
            access.require_site(hidden["site"]["id"])
        assert hidden["site"]["id"] not in str(refusal.value)


async def test_a_punch_item_whose_location_is_gone_stays_on_its_site(
    app: FastAPI, client: AsyncClient
) -> None:
    """SQLite used to let a location go while a punch item was on it."""
    own = await create_hierarchy(client, "A")
    item = await create_punch_item(client, location_id=own["room"]["id"])
    other = await create_hierarchy(client, "B")
    _, caller = await create_scoped_user(client, "orphan-eng", site_ids=[own["site"]["id"]])
    _, outsider = await create_scoped_user(client, "other-eng", site_ids=[other["site"]["id"]])
    with app.state.session_factory() as session:
        if session.get_bind().dialect.name != "sqlite":
            pytest.skip("PostgreSQL keeps the location")
        session.execute(delete(Location).where(Location.id == own["room"]["id"]))
        session.commit()
    path = f"/api/v1/punch-items/{item['id']}/start"

    missing = await client.post(path, headers=outsider)
    assert missing.status_code == 404, missing.text

    started = await client.post(path, headers=caller)
    assert started.status_code == 200, started.text
    trail = await client.get(
        "/api/v1/audit-entries", params={"entity_type": "punch_item", "entity_id": item["id"]}
    )
    assert trail.json()["items"][0]["action"] == "status_changed"
    assert trail.json()["items"][0]["scope"] == f"site:{own['site']['id']}"


async def test_every_write_records_the_grant_that_covered_it(  # noqa: PLR0915
    client: AsyncClient,
) -> None:
    """One site from its first asset to its last permit, by engineers who hold no other.

    The filter already refuses what a grant does not cover. The check behind it
    is what puts the grant in the audit entry, and without it the readers of
    the site would lose the entry.
    """
    own = await populate_site(client, "A")
    grants = [own["site"]["id"]]
    _, caller = await create_scoped_user(client, "scoped-eng", site_ids=grants)
    _, second = await create_scoped_user(client, "scoped-second", site_ids=grants)
    spare = await create_location(client, "room", "L1-SP", "Spare room", own["floor"]["id"])
    asset, room, floor = own["asset"], own["room"], own["floor"]
    done = set()

    async def write(
        route: str,
        record: dict[str, Any] | None = None,
        headers: dict[str, str] = caller,
        **body: Any,
    ) -> dict[str, Any]:
        method, path = route.split(" ")
        url = f"/api/v1/{path}".replace("{id}", record["id"] if record else "")
        answer = await client.request(method, url, headers=headers, **body)
        assert answer.is_success, f"{route}: {answer.text}"
        done.add(route)
        return answer.json() if answer.content else {}

    def reading(name: str) -> dict[str, Any]:
        return {"files": {"file": (f"{name}.txt", name.encode(), "text/plain")}}

    new_room = {"kind": "room", "code": "L1-EL", "name": "Switchroom", "parent_id": floor["id"]}
    await write("POST locations", json=new_room)
    await write("PATCH locations/{id}", room, json={"name": "Renamed"})
    await write("DELETE locations/{id}", spare)
    new_asset = {"tag": "UPS-X-02", "name": "UPS 2", "asset_type": "ups", "criticality": "critical"}
    other = await write("POST assets", json={**new_asset, "location_id": room["id"]})
    await write("PATCH assets/{id}", other, json={"location_id": floor["id"]})
    await write("POST assets/{id}/transition", other, json={"to_status": "installed"})

    new_order = {"order_type": "preventive", "title": "Battery check", "due_date": "2026-12-01"}
    called_off = await write("POST maintenance-orders", json={**new_order, "asset_id": asset["id"]})
    await write("PATCH maintenance-orders/{id}", called_off, json={"title": "Renamed"})
    await write("POST maintenance-orders/{id}/schedule", called_off)
    new_permit = {"order_id": called_off["id"], "scope": "Isolate the output breaker."}
    revoked = await write("POST work-permits", json=new_permit)
    await write("POST work-permits/{id}/issue", revoked, second)
    await write("POST work-permits/{id}/revoke", revoked)
    for ending, headers in (("withdraw", caller), ("decline", second)):
        request = await write("POST work-permits", json=new_permit)
        await write(f"POST work-permits/{{id}}/{ending}", request, headers, json={"reason": "No."})
    await write("POST maintenance-orders/{id}/cancel", called_off)
    order, permit = own["order"], own["permit"]
    await write("POST maintenance-orders/{id}/evidence-files", order, **reading("order"))
    await write("POST work-permits/{id}/issue", permit)
    await write("POST work-permits/{id}/evidence-files", permit, **reading("permit"))
    await write("POST work-permits/{id}/close", permit, json={"completion_note": "Done."})
    await write("POST maintenance-orders/{id}/start", order)
    await write("POST maintenance-orders/{id}/complete", order, json={"completion_notes": "Done."})

    new_incident = {"severity": "high", "title": "Fault alarm", "asset_id": asset["id"]}
    dismissed, incident = await write("POST incidents", json=new_incident), own["incident"]
    for investigated in (dismissed, incident):
        await write("POST incidents/{id}/start-investigation", investigated)
    await write("POST incidents/{id}/dismiss", dismissed)
    await write("POST incidents/{id}/corrective-order", incident, json={"due_date": "2026-12-01"})
    await write("POST incidents/{id}/resolve", incident, json={"resolution_notes": "Fixed."})

    new_test = {"title": "Load test", "planned_date": "2026-12-01", "asset_id": asset["id"]}
    passed, failed = await write("POST commissioning-tests", json=new_test), own["test"]
    witness = {"json": {"witness": "test-witness"}}
    await write("POST commissioning-tests/{id}/pass", passed, **witness)
    await write("POST commissioning-tests/{id}/evidence", failed, json={"note": "Done."})
    await write("POST commissioning-tests/{id}/evidence-files", failed, **reading("test"))
    await write("POST commissioning-tests/{id}/fail", failed, **witness)
    await write("POST commissioning-tests/{id}/punch-item", failed, json={"severity": "minor"})

    new_item = {"category": "defect", "severity": "minor", "title": "Loose cover"}
    await write("POST punch-items", json={**new_item, "asset_id": asset["id"]})
    await write("POST punch-items", json={**new_item, "location_id": room["id"]})
    for item in (own["punch_item"], own["room_punch_item"]):
        await write("POST punch-items/{id}/start", item)
        await write("POST punch-items/{id}/evidence-files", item, **reading(item["id"]))
        await write("POST punch-items/{id}/close", item, second, json={"closing_note": "Done."})

    listed = {*ON_A_RECORD, *(reference.route for reference in REFERENCES)}
    assert done == {re.sub(r"\{\w+\}", "{id}", route.replace("/api/v1/", "")) for route in listed}
    for actor in ("scoped-eng", "scoped-second"):
        trail = await client.get(
            "/api/v1/audit-entries", params={"actor": actor, "limit": 200}, headers=ADMIN
        )
        assert {entry["scope"] for entry in trail.json()["items"]} == {f"site:{grants[0]}"}
