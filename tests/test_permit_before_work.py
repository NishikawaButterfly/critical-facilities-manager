"""An order starts only under an issued permit, unless the installation says otherwise."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cfm.config import Settings
from cfm.demo import SEED_ADMIN, seed_demo
from cfm.main import create_app

from .conftest import (
    ACTOR,
    APPROVER,
    build_app,
    create_asset,
    create_hierarchy,
    create_order,
    create_permit,
)

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def _installation(database_url: str, **settings: str) -> AsyncIterator[AsyncClient]:
    async with (
        build_app(database_url, **settings) as app,
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver", headers=ACTOR
        ) as client,
    ):
        yield client


@pytest.fixture
async def strict(database_url: str) -> AsyncIterator[AsyncClient]:
    """An installation where work on every asset needs a permit, as it is by default."""
    async with _installation(database_url, permit_required_from="low") as client:
        yield client


async def _scheduled_order(client: AsyncClient, **asset: Any) -> dict[str, Any]:
    hierarchy = await create_hierarchy(client)
    unit = await create_asset(client, hierarchy["room"]["id"], status="operational", **asset)
    order = await create_order(client, unit["id"])
    await client.post(f"/api/v1/maintenance-orders/{order['id']}/schedule")
    return order


async def _start(client: AsyncClient, order: dict[str, Any]) -> tuple[int, str | None]:
    answer = await client.post(f"/api/v1/maintenance-orders/{order['id']}/start")
    return answer.status_code, answer.json().get("error_code")


REFUSED = (409, "maintenance_order.permit_required")


async def test_an_order_starts_only_with_an_issued_permit(strict: AsyncClient) -> None:
    order = await _scheduled_order(strict)
    trail = f"/api/v1/audit-entries?entity_id={order['id']}"
    before = (await strict.get(trail)).json()

    assert await _start(strict, order) == REFUSED
    permit = await create_permit(strict, order["id"])
    assert await _start(strict, order) == REFUSED
    assert (await strict.get(trail)).json() == before

    await strict.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    assert await _start(strict, order) == (200, None)


@pytest.mark.parametrize(
    "steps",
    [
        [("issue", APPROVER, None), ("close", ACTOR, {"completion_note": "Done."})],
        [("issue", APPROVER, None), ("revoke", ACTOR, None)],
        [("withdraw", ACTOR, {"reason": "Raised twice."})],
        [("decline", APPROVER, {"reason": "Raised twice."})],
    ],
    ids=["closed", "revoked", "withdrawn", "declined"],
)
async def test_a_permit_that_has_ended_starts_no_order(
    strict: AsyncClient, steps: list[tuple[str, dict[str, str], dict[str, str] | None]]
) -> None:
    order = await _scheduled_order(strict)
    permit = await create_permit(strict, order["id"])
    for step, headers, body in steps:
        url = f"/api/v1/work-permits/{permit['id']}/{step}"
        ended = await strict.post(url, json=body, headers=headers)
        assert ended.status_code == 200, ended.text
    assert await _start(strict, order) == REFUSED


async def test_the_permit_of_another_order_starts_no_order(strict: AsyncClient) -> None:
    order = await _scheduled_order(strict)
    other = await create_order(strict, order["asset_id"], title="Another job")
    await strict.post(f"/api/v1/maintenance-orders/{other['id']}/schedule")
    permit = await create_permit(strict, other["id"])
    await strict.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    assert await _start(strict, order) == REFUSED


async def test_an_order_goes_on_when_its_permit_is_revoked(strict: AsyncClient) -> None:
    order = await _scheduled_order(strict)
    permit = await create_permit(strict, order["id"])
    await strict.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    assert await _start(strict, order) == (200, None)
    await strict.post(f"/api/v1/work-permits/{permit['id']}/revoke")
    current = await strict.get(f"/api/v1/maintenance-orders/{order['id']}")
    assert current.json()["status"] == "in_progress"


@pytest.mark.parametrize(
    ("required_from", "criticality", "answer"),
    [
        ("low", "low", REFUSED),
        ("high", "medium", (200, None)),
        ("high", "high", REFUSED),
        ("high", "critical", REFUSED),
        ("critical", "high", (200, None)),
        ("never", "critical", (200, None)),
    ],
)
async def test_the_installation_says_from_which_criticality(
    database_url: str, required_from: str, criticality: str, answer: tuple[int, str | None]
) -> None:
    async with _installation(database_url, permit_required_from=required_from) as client:
        order = await _scheduled_order(client, criticality=criticality)
        assert await _start(client, order) == answer


async def test_every_order_of_the_demo_was_started_under_a_permit(tmp_path: Path) -> None:
    database_url = f"sqlite:///{(tmp_path / 'seed.db').as_posix()}"
    seeded = seed_demo(database_url)
    application = create_app(Settings(database_url=database_url, docs_enabled=False))
    async with (
        application.router.lifespan_context(application),
        AsyncClient(
            transport=ASGITransport(app=application),
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {seeded.tokens[SEED_ADMIN]}"},
        ) as client,
    ):
        permits = (await client.get("/api/v1/work-permits?limit=200")).json()["items"]
        order_of = {permit["id"]: permit["order_id"] for permit in permits}
        trail = (await client.get("/api/v1/audit-entries?limit=200")).json()["items"]
        authorized, started = set(), set()
        for entry in reversed(trail):
            status = (entry["after"] or {}).get("status")
            if entry["entity_type"] == "work_permit" and status == "issued":
                authorized.add(order_of[entry["entity_id"]])
            elif entry["entity_type"] == "work_permit" and status in {"closed", "revoked"}:
                authorized.discard(order_of[entry["entity_id"]])
            elif entry["entity_type"] == "maintenance_order" and status == "in_progress":
                started.add(entry["entity_id"])
                assert entry["entity_id"] in authorized
        assert len(started) == 2
