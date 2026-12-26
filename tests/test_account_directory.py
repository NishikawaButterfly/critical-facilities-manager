"""Who has an account, a token or a grant is for administrators alone to read.

``/users`` answers only to the admin role. The audit trail holds an entry for
each change to an account, and recording a commissioning result names one:
neither may answer the question that ``/users`` refuses.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import event

from cfm.services import site_grants, tokens, users

from .conftest import (
    ADMIN,
    create_asset,
    create_commissioning_test,
    create_hierarchy,
    create_scoped_user,
)

pytestmark = pytest.mark.anyio

TRAIL = "/api/v1/audit-entries"
ACCOUNT_ENTRIES = (users.ENTITY_TYPE, tokens.ENTITY_TYPE, site_grants.ENTITY_TYPE)


async def reader(
    client: AsyncClient, role: str, reach: str, site_id: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """A user with ``role`` whose grants cover everything, one site or nothing."""
    user, headers = await create_scoped_user(
        client, f"{reach}-{role}", role=role, site_ids=None if reach == "everywhere" else [site_id]
    )
    if reach == "nowhere":
        grants = f"/api/v1/users/{user['id']}/site-grants"
        for grant in (await client.get(grants, headers=ADMIN)).json()["items"]:
            removed = await client.delete(f"{grants}/{grant['id']}", headers=ADMIN)
            assert removed.status_code == 204, removed.text
    return user, headers


async def entries(
    client: AsyncClient, headers: dict[str, str], **filters: str
) -> list[dict[str, Any]]:
    """Every entry a reader gets, checked against the total they are told."""
    response = await client.get(TRAIL, params={"limit": 200, **filters}, headers=headers)
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["total"] == len(page["items"])
    items: list[dict[str, Any]] = page["items"]
    return items


async def write_account_entries(client: AsyncClient) -> tuple[str, str]:
    """An asset on a site, and an entry of every kind about one account."""
    site = await create_hierarchy(client, "A")
    asset = await create_asset(client, site["room"]["id"], tag="UPS-A-01")
    site_id = site["site"]["id"]
    subject, _ = await create_scoped_user(client, "someone-else", site_ids=[site_id])
    granted = await client.post(
        f"/api/v1/users/{subject['id']}/site-grants", json={"site_id": None}, headers=ADMIN
    )
    assert granted.status_code == 201, granted.text
    assert asset["site_id"] == site_id
    return site_id, subject["id"]


@pytest.mark.parametrize("reach", ["everywhere", "one-site", "nowhere"])
@pytest.mark.parametrize("role", ["viewer", "engineer"])
async def test_the_trail_keeps_account_entries_from_other_roles(
    client: AsyncClient, role: str, reach: str
) -> None:
    site_id, subject_id = await write_account_entries(client)
    _, headers = await reader(client, role, reach, site_id)

    seen = await entries(client, headers)
    assert not [entry for entry in seen if entry["entity_type"] in ACCOUNT_ENTRIES]
    # The rest of the trail is still there for whoever reads the whole of it.
    assert bool(seen) == (reach == "everywhere")
    for entity_type in ACCOUNT_ENTRIES:
        assert await entries(client, headers, entity_type=entity_type) == []
    assert await entries(client, headers, entity_id=subject_id) == []
    assert await entries(client, headers, actor="test-admin") == []


@pytest.mark.parametrize("reach", ["everywhere", "one-site", "nowhere"])
async def test_an_administrator_reads_account_entries_whatever_their_grants(
    client: AsyncClient, reach: str
) -> None:
    site_id, subject_id = await write_account_entries(client)
    _, headers = await reader(client, "admin", reach, site_id)

    seen = await entries(client, headers)
    assert {entry["entity_type"] for entry in seen} >= set(ACCOUNT_ENTRIES)
    assert [entry["action"] for entry in await entries(client, headers, entity_id=subject_id)] == [
        "created"
    ]
    # Nothing else comes with them: the rest of the trail follows the grants.
    others = [entry for entry in seen if entry["entity_type"] not in ACCOUNT_ENTRIES]
    assert bool(others) == (reach == "everywhere")


async def pass_test(client: AsyncClient, asset_id: str, witness: str) -> Response:
    """The answer to passing a new test on an asset with this witness."""
    test = await create_commissioning_test(client, asset_id)
    return await client.post(
        f"/api/v1/commissioning-tests/{test['id']}/pass", json={"witness": witness}
    )


@pytest.mark.parametrize("reach", ["everywhere", "one-site"])
async def test_a_witness_covers_the_tests_site(client: AsyncClient, reach: str) -> None:
    site = await create_hierarchy(client, "A")
    asset = await create_asset(client, site["room"]["id"], tag="UPS-A-01")
    witness, _ = await reader(client, "viewer", reach, site["site"]["id"])

    accepted = await pass_test(client, asset["id"], witness["username"])

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["witnessed_by"] == witness["username"]


async def test_refused_witnesses_look_alike(app: FastAPI, client: AsyncClient) -> None:
    """Neither the answer nor the queries behind it say why a name was refused."""
    site = await create_hierarchy(client, "A")
    elsewhere = await create_hierarchy(client, "B")
    asset = await create_asset(client, site["room"]["id"], tag="UPS-A-01")
    # The other site has an asset too: a grant there must not count here.
    await create_asset(client, elsewhere["room"]["id"], tag="UPS-B-01")
    await reader(client, "engineer", "one-site", elsewhere["site"]["id"])
    await reader(client, "engineer", "nowhere", site["site"]["id"])
    former, _ = await reader(client, "viewer", "everywhere", "")
    left = await client.post(f"/api/v1/users/{former['id']}/deactivate", headers=ADMIN)
    assert left.status_code == 200, left.text

    statements: list[str] = []

    def track(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    answers = []
    for name in ("no-such-user", former["username"], "one-site-engineer", "nowhere-engineer"):
        test = await create_commissioning_test(client, asset["id"])
        path = f"/api/v1/commissioning-tests/{test['id']}"
        statements.clear()
        event.listen(app.state.engine, "before_cursor_execute", track)
        try:
            refused = await client.post(f"{path}/pass", json={"witness": name})
        finally:
            event.remove(app.state.engine, "before_cursor_execute", track)
        answers.append(
            (
                refused.status_code,
                refused.text.replace(name, "<name>").replace(test["id"], "<id>"),
                list(statements),
            )
        )
        assert (await client.get(path)).json()["status"] == "pending"

    assert answers == [answers[0]] * 4
    assert answers[0][0] == 422
    assert "commissioning_test.witness_not_active_user" in answers[0][1]
