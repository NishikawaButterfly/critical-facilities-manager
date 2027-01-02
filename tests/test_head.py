"""HEAD gets the answer of GET without its body, at every address that answers GET.

The addresses come from the routes of the application and from the files of the
page, so a new one is held to this without a change here. httpx shows no body
for an answer to HEAD, whatever the server sent. What follows the header block
is therefore read from the bytes of a real server.
"""

from __future__ import annotations

import re
import socket
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from starlette.routing import Mount

from cfm.database import Base
from cfm.ratelimit import AuthRateLimiter
from cfm.web import WEB_DIR, WEB_PREFIX

from .conftest import (
    ACTOR,
    ADMIN,
    VIEWER,
    build_app,
    create_asset,
    create_constraint,
    create_hierarchy,
    create_procedure,
    create_scoped_user,
    populate_site,
    serve,
)

pytestmark = pytest.mark.anyio

WRONG = {"Authorization": "Bearer wrong"}
PARAMETER = re.compile(r"\{(\w+)\}")

# What GET answers to each caller over all the requests, so that the
# comparison is known to have met every kind of answer.
ANSWERS = {
    "no token": {200, 307, 401, 404},
    "wrong token": {200, 307, 401, 404},
    "admin": {200, 307, 404, 422},
    "engineer": {200, 307, 403, 404, 422},
    "viewer": {200, 307, 403, 404, 422},
    "engineer of another site": {200, 307, 403, 404, 422},
}


@pytest.fixture
async def app(database_url: str) -> AsyncIterator[FastAPI]:
    """The application with its documentation, which the other tests leave out."""
    async with build_app(database_url, docs_enabled=True, auth_max_failures=0) as application:
        yield application


def client_of(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


def routes_with(app: FastAPI, method: str) -> set[str]:
    """The path of each route that names ``method``, its parameters not filled in."""
    return {
        str(route.path)
        for route in iter_route_contexts(app.routes)
        if method in (route.methods or ())
    }


def page_files(app: FastAPI) -> set[str]:
    """The address of each file of the page, and of the page itself."""
    assert [route.path for route in app.routes if isinstance(route, Mount)] == [WEB_PREFIX]
    files = {path.relative_to(WEB_DIR).as_posix() for path in WEB_DIR.rglob("*") if path.is_file()}
    assert "index.html" in files
    return {f"{WEB_PREFIX}/{name}" for name in files | {""}}


def filled(path: str, values: Mapping[str, object]) -> str:
    return PARAMETER.sub(lambda parameter: str(values[parameter[1]]), path)


def requests_to(app: FastAPI, records: Mapping[str, object]) -> list[str]:
    """Each address that answers GET: as it is, with a bad query, for an unknown record."""
    paths = routes_with(app, "GET")
    documented = app.openapi()["paths"].items()
    assert {path for path, operations in documented if "get" in operations} < paths
    addresses = {filled(path, records) for path in paths} | page_files(app)
    unknown = {PARAMETER.sub("unknown", path) for path in paths}
    nothing_there = {f"{WEB_PREFIX}/nothing.js", "/nothing", WEB_PREFIX}
    return sorted(
        addresses | {f"{address}?limit=0" for address in addresses} | unknown | nothing_there
    )


async def records_of(app: FastAPI) -> tuple[dict[str, object], dict[str, str]]:
    """A record for each parameter of a path, and the token of a user of another site."""
    async with client_of(app) as client:
        site = await populate_site(client, "A")
        elsewhere = await create_hierarchy(client, "B")
        user, other_site = await create_scoped_user(
            client, "elsewhere", site_ids=[elsewhere["site"]["id"]]
        )
        procedure = await create_procedure(client)
        second = await create_asset(client, site["room"]["id"], tag="UPS-A-02")
        constraint = await create_constraint(client, [site["asset"]["id"], second["id"]])
        attached = await client.post(
            f"/api/v1/maintenance-orders/{site['order']['id']}/evidence-files",
            files={"file": ("reading.txt", b"12.4 V", "text/plain")},
            headers=ACTOR,
        )
        assert attached.status_code == 201, attached.text
    attachment = attached.json()
    records: dict[str, object] = {
        "location_id": site["room"]["id"],
        "asset_id": site["asset"]["id"],
        "order_id": site["order"]["id"],
        "permit_id": site["permit"]["id"],
        "incident_id": site["incident"]["id"],
        "test_id": site["test"]["id"],
        "punch_item_id": site["punch_item"]["id"],
        "procedure_id": procedure["id"],
        "constraint_id": constraint["id"],
        "user_id": user["id"],
        "attachment_id": attachment["id"],
        "object_id": attachment["evidence_object"]["id"],
    }
    return records, other_site


def told(response: Response) -> tuple[int, list[tuple[str, str]]]:
    """The status and the header fields of an answer."""
    return response.status_code, sorted(response.headers.multi_items())


async def differences(
    client: AsyncClient, addresses: list[str], headers: dict[str, str]
) -> tuple[dict[str, Any], set[int]]:
    """Each address where HEAD and GET differ, with both answers, and the statuses of GET."""
    found, statuses = {}, set()
    for address in addresses:
        get = told(await client.get(address, headers=headers))
        head = told(await client.head(address, headers=headers))
        statuses.add(get[0])
        if head != get:
            found[address] = {"GET": get, "HEAD": head}
    return found, statuses


@pytest.mark.parametrize("caller", ANSWERS)
async def test_head_gets_the_status_and_the_headers_of_get(app: FastAPI, caller: str) -> None:
    records, other_site = await records_of(app)
    headers = {
        "no token": {},
        "wrong token": WRONG,
        "admin": ADMIN,
        "engineer": ACTOR,
        "viewer": VIEWER,
        "engineer of another site": other_site,
    }[caller]
    async with client_of(app) as client:
        found, statuses = await differences(client, requests_to(app, records), headers)
    assert found == {}
    assert statuses == ANSWERS[caller]


async def test_an_api_below_the_address_of_the_page_answers_head_too(database_url: str) -> None:
    """The prefix of the API may lie under ``/ui``, where the files of the page are mounted."""
    settings = {"api_prefix": f"{WEB_PREFIX}/api", "docs_enabled": True, "auth_max_failures": 0}
    async with build_app(database_url, **settings) as application:
        paths = {PARAMETER.sub("unknown", path) for path in routes_with(application, "GET")}
        async with client_of(application) as client:
            for headers in ({}, VIEWER, ADMIN):
                found, statuses = await differences(client, sorted(paths), headers)
                assert found == {}
                assert (401 in statuses) is (not headers)


async def test_a_locked_source_gets_the_same_refusal(app: FastAPI) -> None:
    records, _ = await records_of(app)
    app.state.auth_limiter = AuthRateLimiter(
        max_failures=1, window_seconds=60, lockout_seconds=300, clock=lambda: 1_000.0
    )
    async with client_of(app) as client:
        assert (await client.get("/api/v1/me", headers=WRONG)).status_code == 401
        found, statuses = await differences(client, requests_to(app, records), ADMIN)
        refused = await client.head("/api/v1/me", headers=ADMIN)
    assert found == {}
    assert 429 in statuses
    assert (refused.status_code, refused.headers["Retry-After"]) == (429, "300")


@pytest.mark.parametrize("methods", [["HEAD"], ["GET"], ["HEAD", "GET"]], ids="-".join)
async def test_a_bad_token_counts_as_it_does_with_get(app: FastAPI, methods: list[str]) -> None:
    app.state.auth_limiter = AuthRateLimiter(
        max_failures=4, window_seconds=60, lockout_seconds=300, clock=lambda: 1_000.0
    )
    turns = [methods[turn % len(methods)] for turn in range(4)]
    async with client_of(app) as client:
        for method in turns:
            # Neither a request without a token nor a good one counts.
            assert (await client.request(method, "/api/v1/me")).status_code == 401
            assert (await client.request(method, "/api/v1/me", headers=ACTOR)).status_code == 200
            assert (await client.request(method, "/api/v1/me", headers=WRONG)).status_code == 401
        assert (await client.request(methods[0], "/api/v1/me", headers=ACTOR)).status_code == 429


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_reading_leaves_every_table_as_it_was(app: FastAPI, method: str) -> None:
    """GET records nothing, neither in the audit trail nor on a token, and so HEAD does not."""
    records, _ = await records_of(app)

    def rows() -> dict[str, list[Any]]:
        with app.state.session_factory() as session:
            return {
                table.name: session.execute(select(table).order_by(*table.primary_key)).all()
                for table in Base.metadata.sorted_tables
            }

    before = rows()
    assert before["audit_entries"]
    async with client_of(app) as client:
        for headers in ({}, WRONG, ADMIN, VIEWER):
            for address in requests_to(app, records):
                await client.request(method, address, headers=headers)
    assert rows() == before


async def test_an_address_without_get_still_refuses_head(app: FastAPI) -> None:
    others = {
        PARAMETER.sub("unknown", path)
        for method in ("POST", "PUT", "PATCH", "DELETE")
        for path in routes_with(app, method) - routes_with(app, "GET")
    }
    assert others
    async with client_of(app) as client:
        found, statuses = await differences(client, sorted(others), ADMIN)
    assert found == {}
    assert statuses == {405}


def exchange(base_url: str, method: str, address: str, headers: Mapping[str, str]) -> bytes:
    """What the server sends for a request and for a second one on the same connection."""
    fields = [f"{name}: {value}" for name, value in headers.items()]
    first = [f"{method} {address} HTTP/1.1", "Host: cfm.example", *fields, "", ""]
    second = ["GET /api/v1/health HTTP/1.1", "Host: cfm.example", "Connection: close", "", ""]
    where = urlsplit(base_url)
    assert where.hostname and where.port
    with socket.create_connection((where.hostname, where.port), timeout=10) as connection:
        connection.sendall("\r\n".join(first).encode())
        received = b""
        while b"\r\n\r\n" not in received:
            received += connection.recv(65536)
        connection.sendall("\r\n".join(second).encode())
        return received + b"".join(iter(lambda: connection.recv(65536), b""))


def head_and_rest(answer: bytes) -> tuple[list[bytes], bytes]:
    """The status line and the fields that do not change with the time, and what follows them."""
    block, _, rest = answer.partition(b"\r\n\r\n")
    return [line for line in block.split(b"\r\n") if not line.lower().startswith(b"date:")], rest


@pytest.fixture(params=["httptools", "h11"])
def served(app: FastAPI, request: pytest.FixtureRequest) -> Iterator[str]:
    """A real server, with each of the two HTTP implementations of uvicorn."""
    with serve(app, http=request.param) as base_url:
        yield base_url


async def test_no_byte_of_a_body_follows_the_headers(app: FastAPI, served: str) -> None:
    records, _ = await records_of(app)
    wrong = {}
    for headers in ({}, VIEWER):
        for address in requests_to(app, records):
            get, body_and_next = head_and_rest(exchange(served, "GET", address, headers))
            head, rest = head_and_rest(exchange(served, "HEAD", address, headers))
            # The answer to the second request starts where the headers of the first end.
            if head != get or not rest.startswith(b"HTTP/1.1 200 OK\r\n"):
                wrong[address] = (get[0], head[0], rest[:40])
            length = int(next(line for line in get if line.startswith(b"content-length:"))[15:])
            assert body_and_next[length:].startswith(b"HTTP/1.1 200 OK\r\n")
    assert wrong == {}
