from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text

from cfm.models import MaintenanceOrder

from .conftest import (
    ACTOR,
    APPROVER,
    create_approved_procedure,
    create_asset,
    create_hierarchy,
    create_order,
    create_permit,
    create_procedure,
)

pytestmark = pytest.mark.anyio

Headers = dict[str, str]


async def _order(client: AsyncClient, *steps: str, **overrides: Any) -> dict[str, Any]:
    """Create an order against a fresh asset and walk it through the given steps."""
    hierarchy = await create_hierarchy(client)
    asset = await create_asset(client, hierarchy["room"]["id"], status="operational")
    order = await create_order(client, asset["id"], **overrides)
    for step in steps:
        body = {"completion_notes": "Done."} if step == "complete" else None
        response = await client.post(
            f"/api/v1/maintenance-orders/{order['id']}/{step}", json=body, headers=ACTOR
        )
        assert response.status_code == 200, response.text
    refreshed = await client.get(f"/api/v1/maintenance-orders/{order['id']}")
    payload: dict[str, Any] = refreshed.json()
    return payload


async def test_create_permit_on_scheduled_order(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    assert permit["status"] == "requested"
    assert permit["order_id"] == order["id"]
    assert permit["procedure_id"] is None
    assert permit["requested_by"] == "test-engineer"
    assert permit["issued_by"] is None
    assert permit["completion_note"] is None


async def test_create_permit_on_in_progress_order(client: AsyncClient) -> None:
    order = await _order(client, "schedule", "start")
    permit = await create_permit(client, order["id"])
    assert permit["status"] == "requested"


@pytest.mark.parametrize(
    "steps",
    [[], ["schedule", "start", "complete"], ["cancel"]],
    ids=["draft", "done", "cancelled"],
)
async def test_create_permit_rejects_inactive_orders(client: AsyncClient, steps: list[str]) -> None:
    order = await _order(client, *steps)
    response = await client.post(
        "/api/v1/work-permits",
        json={"order_id": order["id"], "scope": "Any work at all."},
        headers=ACTOR,
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "work_permit.order_not_active"


async def test_create_permit_with_unknown_order(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/work-permits",
        json={"order_id": "missing-id", "scope": "Any work at all."},
        headers=ACTOR,
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "work_permit.order_not_found"


async def test_create_permit_with_approved_procedure(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    procedure = await create_approved_procedure(client)
    permit = await create_permit(client, order["id"], procedure_id=procedure["id"])
    assert permit["procedure_id"] == procedure["id"]


@pytest.mark.parametrize("prepare", ["draft", "retired"])
async def test_create_permit_rejects_unapproved_procedures(
    client: AsyncClient, prepare: str
) -> None:
    order = await _order(client, "schedule")
    if prepare == "draft":
        procedure = await create_procedure(client)
    else:
        procedure = await create_approved_procedure(client)
        await client.post(f"/api/v1/procedures/{procedure['id']}/retire", headers=ACTOR)
    response = await client.post(
        "/api/v1/work-permits",
        json={
            "order_id": order["id"],
            "procedure_id": procedure["id"],
            "scope": "Any work at all.",
        },
        headers=ACTOR,
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "work_permit.procedure_not_approved"


async def test_create_permit_with_unknown_procedure(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    response = await client.post(
        "/api/v1/work-permits",
        json={
            "order_id": order["id"],
            "procedure_id": "missing-id",
            "scope": "Any work at all.",
        },
        headers=ACTOR,
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "work_permit.procedure_not_found"


async def test_issue_requires_a_distinct_actor(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])

    rejected = await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=ACTOR)
    assert rejected.status_code == 409
    assert rejected.json()["error_code"] == "work_permit.issuer_must_differ"

    issued = await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    assert issued.status_code == 200
    assert issued.json()["status"] == "issued"
    assert issued.json()["issued_by"] == "test-approver"


async def test_close_requires_a_completion_note(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)

    missing_body = await client.post(f"/api/v1/work-permits/{permit['id']}/close", headers=ACTOR)
    assert missing_body.status_code == 422
    assert missing_body.json()["error_code"] == "api.validation_failed"

    blank_note = await client.post(
        f"/api/v1/work-permits/{permit['id']}/close",
        json={"completion_note": "   "},
        headers=ACTOR,
    )
    assert blank_note.status_code == 422
    assert blank_note.json()["error_code"] == "work_permit.completion_note_required"

    closed = await client.post(
        f"/api/v1/work-permits/{permit['id']}/close",
        json={"completion_note": "Work verified complete; area returned to service."},
        headers=ACTOR,
    )
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"
    assert closed.json()["completion_note"] == "Work verified complete; area returned to service."


async def test_revoke_with_an_optional_reason(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)

    revoked = await client.post(
        f"/api/v1/work-permits/{permit['id']}/revoke",
        json={"reason": "Fire alarm test scheduled in the same room."},
        headers=APPROVER,
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["completion_note"] == "Fire alarm test scheduled in the same room."


@pytest.mark.parametrize(
    ("action", "headers", "actor", "status"),
    [
        ("withdraw", ACTOR, "test-engineer", "withdrawn"),
        ("decline", APPROVER, "test-approver", "declined"),
    ],
)
async def test_a_request_ends_without_an_authorization(
    client: AsyncClient, action: str, headers: Headers, actor: str, status: str
) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    url = f"/api/v1/work-permits/{permit['id']}"

    ended = await client.post(
        f"{url}/{action}", json={"reason": " Raised twice. "}, headers=headers
    )

    assert ended.status_code == 200, ended.text
    assert ended.json()["status"] == status
    assert ended.json()["completion_note"] == "Raised twice."
    assert ended.json()["issued_by"] is None
    trail = await client.get(f"/api/v1/audit-entries?entity_id={permit['id']}")
    ending, creation = trail.json()["items"]
    assert creation["action"] == "created"
    assert (ending["action"], ending["actor"]) == ("status_changed", actor)
    assert ending["before"] == {"status": "requested", "completion_note": None}
    assert ending["after"] == {"status": status, "completion_note": "Raised twice."}
    listed = await client.get(f"/api/v1/work-permits?status={status}")
    assert [item["id"] for item in listed.json()["items"]] == [permit["id"]]


async def test_a_request_on_an_order_that_is_over_can_still_end(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    await client.post(f"/api/v1/maintenance-orders/{order['id']}/cancel", headers=ACTOR)

    ended = await client.post(
        f"/api/v1/work-permits/{permit['id']}/withdraw",
        json={"reason": "The order was cancelled."},
        headers=ACTOR,
    )

    assert ended.status_code == 200, ended.text
    assert ended.json()["status"] == "withdrawn"


@pytest.mark.parametrize(
    ("action", "headers", "error_code"),
    [
        ("withdraw", APPROVER, "work_permit.withdrawer_must_be_requester"),
        ("decline", ACTOR, "work_permit.decliner_must_differ"),
    ],
)
async def test_a_request_is_withdrawn_by_its_requester_and_declined_by_another(
    client: AsyncClient, action: str, headers: Headers, error_code: str
) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    url = f"/api/v1/work-permits/{permit['id']}"

    refused = await client.post(f"{url}/{action}", json={"reason": "No."}, headers=headers)

    assert refused.status_code == 409
    assert refused.json()["error_code"] == error_code
    assert (await client.get(url)).json() == permit
    trail = await client.get(f"/api/v1/audit-entries?entity_id={permit['id']}")
    assert trail.json()["total"] == 1


@pytest.mark.parametrize(("action", "headers"), [("withdraw", ACTOR), ("decline", APPROVER)])
@pytest.mark.parametrize(
    ("body", "error_code"),
    [
        (None, "api.validation_failed"),
        ({"reason": ""}, "api.validation_failed"),
        ({"reason": "  "}, "work_permit.reason_required"),
    ],
)
async def test_a_request_does_not_end_without_a_reason(
    client: AsyncClient,
    action: str,
    headers: Headers,
    body: dict[str, str] | None,
    error_code: str,
) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    url = f"/api/v1/work-permits/{permit['id']}"

    refused = await client.post(f"{url}/{action}", json=body, headers=headers)

    assert refused.status_code == 422
    assert refused.json()["error_code"] == error_code
    assert (await client.get(url)).json()["status"] == "requested"


@pytest.mark.parametrize(
    ("action", "prepare"),
    [
        ("close", []),
        ("revoke", []),
        ("withdraw", ["issue"]),
        ("decline", ["issue"]),
        ("issue", ["decline"]),
        ("revoke", ["decline"]),
        ("withdraw", ["decline"]),
        ("decline", ["decline"]),
        ("issue", ["issue"]),
        ("issue", ["issue", "close"]),
        ("close", ["issue", "close"]),
        ("revoke", ["issue", "revoke"]),
    ],
)
async def test_illegal_permit_transitions_rejected(
    client: AsyncClient, action: str, prepare: list[str]
) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    bodies = {
        "close": {"completion_note": "Done."},
        "withdraw": {"reason": "Raised twice."},
        "decline": {"reason": "Raised twice."},
    }
    for step in prepare:
        response = await client.post(
            f"/api/v1/work-permits/{permit['id']}/{step}",
            json=bodies.get(step),
            headers=APPROVER,
        )
        assert response.status_code == 200, response.text

    response = await client.post(
        f"/api/v1/work-permits/{permit['id']}/{action}",
        json=bodies.get(action),
        headers=APPROVER,
    )
    assert response.status_code == 409
    assert response.json()["error_code"] == "work_permit.invalid_transition"


async def test_a_permit_answers_for_itself_before_its_order(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    revoked, requested = [await create_permit(client, order["id"]) for _ in range(2)]
    for path in (
        f"work-permits/{revoked['id']}/issue",
        f"work-permits/{revoked['id']}/revoke",
        f"maintenance-orders/{order['id']}/cancel",
    ):
        response = await client.post(f"/api/v1/{path}", headers=APPROVER)
        assert response.status_code == 200, response.text

    answers = [
        await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=headers)
        for permit, headers in ((revoked, APPROVER), (requested, ACTOR), (requested, APPROVER))
    ]
    assert [answer.json()["error_code"] for answer in answers] == [
        "work_permit.invalid_transition",
        "work_permit.issuer_must_differ",
        "work_permit.order_no_longer_active",
    ]


async def test_order_cannot_complete_with_an_issued_permit(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    await client.post(f"/api/v1/maintenance-orders/{order['id']}/start", headers=ACTOR)

    blocked = await client.post(
        f"/api/v1/maintenance-orders/{order['id']}/complete",
        json={"completion_notes": "All parameters nominal."},
        headers=ACTOR,
    )
    assert blocked.status_code == 409
    assert blocked.json()["error_code"] == "maintenance_order.open_permit"

    still_in_progress = await client.get(f"/api/v1/maintenance-orders/{order['id']}")
    assert still_in_progress.json()["status"] == "in_progress"

    await client.post(
        f"/api/v1/work-permits/{permit['id']}/close",
        json={"completion_note": "Work verified complete."},
        headers=ACTOR,
    )
    completed = await client.post(
        f"/api/v1/maintenance-orders/{order['id']}/complete",
        json={"completion_notes": "All parameters nominal."},
        headers=ACTOR,
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "done"


async def test_revoked_permit_unblocks_completion(client: AsyncClient) -> None:
    order = await _order(client, "schedule", "start")
    permit = await create_permit(client, order["id"])
    await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    await client.post(f"/api/v1/work-permits/{permit['id']}/revoke", headers=APPROVER)

    completed = await client.post(
        f"/api/v1/maintenance-orders/{order['id']}/complete",
        json={"completion_notes": "All parameters nominal."},
        headers=ACTOR,
    )
    assert completed.status_code == 200


async def test_requested_permit_does_not_block_completion(client: AsyncClient) -> None:
    order = await _order(client, "schedule", "start")
    await create_permit(client, order["id"])

    completed = await client.post(
        f"/api/v1/maintenance-orders/{order['id']}/complete",
        json={"completion_notes": "All parameters nominal."},
        headers=ACTOR,
    )
    assert completed.status_code == 200


@pytest.mark.parametrize("steps", [["schedule"], ["schedule", "start"]])
async def test_order_cannot_be_cancelled_with_an_issued_permit(
    client: AsyncClient, steps: list[str]
) -> None:
    """It would leave a live authorization for work that will not happen."""
    order = await _order(client, *steps)
    finished, withdrawn = [await create_permit(client, order["id"]) for _ in range(2)]
    for permit in (finished, withdrawn):
        await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    url = f"/api/v1/maintenance-orders/{order['id']}"
    trail = f"/api/v1/audit-entries?entity_id={order['id']}"
    before = [(await client.get(path)).json() for path in (url, trail)]

    async def cancel() -> Response:
        return await client.post(f"{url}/cancel", json={"reason": "Called off."}, headers=ACTOR)

    refusals = [await cancel()]
    await client.post(
        f"/api/v1/work-permits/{finished['id']}/close",
        json={"completion_note": "Area left clear."},
        headers=ACTOR,
    )
    refusals.append(await cancel())
    for refused in refusals:
        assert refused.status_code == 409
        assert refused.json()["error_code"] == "maintenance_order.open_permit"
        assert "before cancelling the order" in refused.json()["detail"]
    assert [(await client.get(path)).json() for path in (url, trail)] == before

    await client.post(f"/api/v1/work-permits/{withdrawn['id']}/revoke", headers=ACTOR)
    cancelled = await cancel()
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["completion_notes"] == "Called off."


async def _refused_issue(client: AsyncClient, permit: dict[str, Any]) -> dict[str, Any]:
    """Try to issue a permit that must stay as it is, and return the problem."""
    url = f"/api/v1/work-permits/{permit['id']}"
    trail = f"/api/v1/audit-entries?entity_id={permit['id']}"
    entries = (await client.get(trail)).json()["total"]
    response = await client.post(f"{url}/issue", headers=APPROVER)
    assert response.status_code == 409, response.text
    assert (await client.get(url)).json() == permit
    assert (await client.get(trail)).json()["total"] == entries
    problem: dict[str, Any] = response.json()
    return problem


@pytest.mark.parametrize("ends", ["complete", "cancel"])
async def test_a_permit_is_not_issued_once_its_order_is_over(
    client: AsyncClient, ends: str
) -> None:
    order = await _order(client, "schedule", "start")
    permit = await create_permit(client, order["id"])
    body = {"completion_notes": "Done."} if ends == "complete" else None
    ended = await client.post(f"/api/v1/maintenance-orders/{order['id']}/{ends}", json=body)
    assert ended.status_code == 200, ended.text
    problem = await _refused_issue(client, permit)
    assert problem["error_code"] == "work_permit.order_no_longer_active"
    assert order["id"] in problem["detail"]


@pytest.mark.parametrize("steps", [["schedule"], ["schedule", "start"]])
async def test_a_permit_is_issued_while_its_order_is_active(
    client: AsyncClient, steps: list[str]
) -> None:
    order = await _order(client, *steps)
    permit = await create_permit(client, order["id"])
    issued = await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    assert issued.status_code == 200, issued.text


async def test_a_permit_is_not_issued_under_a_retired_procedure(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    procedure = await create_approved_procedure(client)
    permit = await create_permit(client, order["id"], procedure_id=procedure["id"])
    retired = await client.post(f"/api/v1/procedures/{procedure['id']}/retire", headers=ACTOR)
    assert retired.status_code == 200, retired.text
    problem = await _refused_issue(client, permit)
    assert problem["error_code"] == "work_permit.procedure_no_longer_approved"
    assert procedure["id"] in problem["detail"]


async def test_retiring_a_procedure_leaves_an_issued_permit_as_it_is(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    procedure = await create_approved_procedure(client)
    permit = await create_permit(client, order["id"], procedure_id=procedure["id"])
    url = f"/api/v1/work-permits/{permit['id']}"
    issued = (await client.post(f"{url}/issue", headers=APPROVER)).json()
    await client.post(f"/api/v1/procedures/{procedure['id']}/retire", headers=ACTOR)
    assert (await client.get(url)).json() == issued
    closed = await client.post(f"{url}/close", json={"completion_note": "Done."}, headers=ACTOR)
    assert closed.status_code == 200, closed.text


def _query_of_the_upgrade_chapter(start: str) -> str:
    chapter = Path(__file__).parents[1] / "docs" / "admin-guide" / "13-upgrades.md"
    queries = re.findall(r"```sql\n(.*?)```", chapter.read_text(encoding="utf-8"), re.DOTALL)
    (query,) = [query for query in queries if query.startswith(start)]
    return str(query)


async def test_the_upgrade_chapter_finds_scheduled_orders_without_an_issued_permit(
    app: FastAPI, client: AsyncClient
) -> None:
    order = await _order(client, "schedule")
    query = _query_of_the_upgrade_chapter("SELECT o.id AS order_id")

    def found() -> list[str]:
        with app.state.session_factory() as session:
            return [row["order_id"] for row in session.execute(text(query)).mappings()]

    assert found() == [order["id"]]
    permit = await create_permit(client, order["id"])
    assert found() == [order["id"]]
    await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    assert found() == []
    await client.post(f"/api/v1/work-permits/{permit['id']}/revoke", headers=APPROVER)
    assert found() == [order["id"]]
    await client.post(f"/api/v1/maintenance-orders/{order['id']}/start", headers=ACTOR)
    assert found() == []


async def test_the_upgrade_chapter_finds_permits_issued_on_an_order_that_is_over(
    app: FastAPI, client: AsyncClient
) -> None:
    """The query runs as it is printed. The state can no longer be reached, so it is written."""
    order = await _order(client, "schedule")
    issued = await create_permit(client, order["id"])
    await create_permit(client, order["id"])
    query = _query_of_the_upgrade_chapter("SELECT p.id AS permit_id")
    await client.post(f"/api/v1/work-permits/{issued['id']}/issue", headers=APPROVER)
    with app.state.session_factory() as session:
        for status, found in (("in_progress", []), ("done", [issued]), ("cancelled", [issued])):
            session.get_one(MaintenanceOrder, order["id"]).status = status
            session.flush()
            rows = session.execute(text(query)).mappings().all()
            assert [row["permit_id"] for row in rows] == [permit["id"] for permit in found]


async def test_list_permits_with_filters(client: AsyncClient) -> None:
    hierarchy = await create_hierarchy(client)
    asset = await create_asset(client, hierarchy["room"]["id"], status="operational")
    order_1 = await create_order(client, asset["id"])
    order_2 = await create_order(client, asset["id"], title="Second inspection")
    for order in (order_1, order_2):
        await client.post(f"/api/v1/maintenance-orders/{order['id']}/schedule", headers=ACTOR)
    await create_permit(client, order_1["id"])
    permit_2 = await create_permit(client, order_2["id"])
    await client.post(f"/api/v1/work-permits/{permit_2['id']}/issue", headers=APPROVER)

    by_order = await client.get("/api/v1/work-permits", params={"order_id": order_1["id"]})
    assert by_order.json()["total"] == 1
    assert by_order.json()["items"][0]["status"] == "requested"

    by_status = await client.get("/api/v1/work-permits", params={"status": "issued"})
    assert by_status.json()["total"] == 1
    assert by_status.json()["items"][0]["id"] == permit_2["id"]


async def test_get_missing_permit(client: AsyncClient) -> None:
    response = await client.get("/api/v1/work-permits/missing-id")
    assert response.status_code == 404
    assert response.json()["error_code"] == "work_permit.not_found"


async def test_permit_audit_trail(client: AsyncClient) -> None:
    order = await _order(client, "schedule")
    permit = await create_permit(client, order["id"])
    await client.post(f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER)
    await client.post(
        f"/api/v1/work-permits/{permit['id']}/close",
        json={"completion_note": "Work verified complete."},
        headers=ACTOR,
    )

    response = await client.get(
        "/api/v1/audit-entries",
        params={"entity_type": "work_permit", "entity_id": permit["id"]},
    )
    entries: list[dict[str, Any]] = response.json()["items"]
    assert [entry["action"] for entry in entries] == ["status_changed", "status_changed", "created"]

    closure, issuance, creation = entries
    assert creation["before"] is None
    assert creation["after"]["status"] == "requested"
    assert creation["after"]["requested_by"] == "test-engineer"

    assert issuance["actor"] == "test-approver"
    assert issuance["before"] == {"status": "requested", "issued_by": None}
    assert issuance["after"] == {"status": "issued", "issued_by": "test-approver"}

    assert closure["before"] == {"status": "issued", "completion_note": None}
    assert closure["after"] == {
        "status": "closed",
        "completion_note": "Work verified complete.",
    }
