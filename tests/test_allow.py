"""A 405 names in Allow every method that the address takes, and no HTTP error loses a header.

The addresses and their methods come from the routes of the application and from
the files of the page, so a new one is held to this without a change here.
"""

from __future__ import annotations

import re
import socket
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from starlette.exceptions import HTTPException

from cfm.problems import PROBLEM_MEDIA_TYPE, PROBLEM_TYPE
from cfm.web import WEB_DIR, WEB_PREFIX

from .conftest import ADMIN, build_app, serve

pytestmark = pytest.mark.anyio

WRONG = {"Authorization": "Bearer wrong"}
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
PARAMETER = re.compile(r"\{\w+\}")


@pytest.fixture(params=["/api/v1", f"{WEB_PREFIX}/api"])
async def app(database_url: str, request: pytest.FixtureRequest) -> AsyncIterator[FastAPI]:
    """The application with its documentation, its API beside the page and below it."""
    async with build_app(
        database_url, api_prefix=request.param, docs_enabled=True, auth_max_failures=0
    ) as application:
        yield application


def client_of(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


def methods_by_address(app: FastAPI) -> dict[str, set[str]]:
    """What each address takes: the methods of all the routes that match it, whatever their order.

    A parameter of a path is filled in with the name of no record.
    """
    routes = [
        (str(route.path), set(route.methods))
        for route in iter_route_contexts(app.routes)
        if route.methods
    ]
    files = {path.relative_to(WEB_DIR).as_posix() for path in WEB_DIR.rglob("*") if path.is_file()}
    addresses = {PARAMETER.sub("unknown", path) for path, _ in routes}
    addresses |= {f"{WEB_PREFIX}/{name}" for name in files | {"", "nothing.js"}}
    found = {}
    for address in sorted(addresses):
        taken: set[str] = set()
        for path, methods in routes:
            if re.fullmatch(PARAMETER.sub("[^/]+", path), address):
                taken |= methods
        if address.startswith(f"{WEB_PREFIX}/"):
            # The files of the page are a mount, which has no list of methods.
            taken.add("GET")
        if "GET" in taken:
            taken.add("HEAD")
        found[address] = taken
    return found


def allow_of(taken: set[str]) -> str:
    return ", ".join(sorted(taken))


@pytest.mark.parametrize("headers", [{}, WRONG, ADMIN], ids=["no token", "wrong token", "admin"])
async def test_a_405_names_every_method_that_the_address_takes(
    app: FastAPI, headers: dict[str, str]
) -> None:
    wrong, lists = {}, set()
    async with client_of(app) as client:
        for address, taken in methods_by_address(app).items():
            for method in METHODS:
                answer = await client.request(method, address, headers=headers)
                told = (answer.status_code == 405, answer.headers.get("Allow"))
                expected = (False, None) if method in taken else (True, allow_of(taken))
                if told != expected:
                    wrong[f"{method} {address}"] = (answer.status_code, told[1], expected[1])
                lists.add(expected[1])
    # An address with one route, and one where a route for GET and one for POST share the path.
    assert {"GET, HEAD", "GET, HEAD, POST"} <= lists
    assert wrong == {}


async def test_the_body_of_a_405_is_the_problem_document(app: FastAPI) -> None:
    async with client_of(app) as client:
        for address, taken in methods_by_address(app).items():
            for method in set(METHODS) - taken - {"HEAD"}:
                answer = await client.request(method, address)
                assert answer.headers["Content-Type"] == PROBLEM_MEDIA_TYPE
                assert answer.json() == {
                    "type": PROBLEM_TYPE,
                    "title": "HTTP error",
                    "status": 405,
                    "detail": "Method Not Allowed",
                    "instance": address,
                    "error_code": "api.http_error",
                }


@pytest.mark.parametrize(
    ("status", "carried", "sent"),
    [
        (403, {"X-Reason": "closed"}, {"x-reason": ["closed"]}),
        (503, {"Retry-After": "30"}, {"retry-after": ["30"]}),
        (401, {"X-Reason": "closed"}, {"x-reason": ["closed"], "www-authenticate": ["Bearer"]}),
        # What the problem document says of itself stays as it is.
        (401, {"www-authenticate": "Basic"}, {"www-authenticate": ["Bearer"]}),
        (400, {"Content-Type": "text/plain"}, {"content-type": [PROBLEM_MEDIA_TYPE]}),
        (400, {"content-length": "1"}, {}),
        (404, None, {}),
    ],
)
async def test_the_headers_of_an_http_error_reach_the_client(
    app: FastAPI, status: int, carried: dict[str, str] | None, sent: dict[str, list[str]]
) -> None:
    def refuse() -> None:
        raise HTTPException(status, detail="Refused here", headers=carried)

    app.add_api_route("/refused", refuse)
    async with client_of(app) as client:
        answer = await client.get("/refused")
    assert (answer.status_code, answer.json()["detail"]) == (status, "Refused here")
    expected = {
        "content-type": [PROBLEM_MEDIA_TYPE],
        "content-length": [str(len(answer.content))],
        "vary": ["Origin"],
        **sent,
    }
    assert {name: answer.headers.get_list(name) for name in answer.headers} == expected


@pytest.fixture(params=[("httptools", ""), ("h11", "/cfm")], ids=["httptools", "h11 below /cfm"])
def served(app: FastAPI, request: pytest.FixtureRequest) -> Iterator[str]:
    """A real server with each HTTP implementation of uvicorn, once below a path of a proxy."""
    http, root_path = request.param
    with serve(app, http=http, root_path=root_path) as base_url:
        yield base_url


def status_and_allow(base_url: str, method: str, address: str) -> tuple[int, list[str]]:
    """The status and every Allow field in the bytes that the server sends."""
    request = [f"{method} {address} HTTP/1.1", "Host: cfm.example", "Connection: close", "", ""]
    where = urlsplit(base_url)
    assert where.hostname and where.port
    with socket.create_connection((where.hostname, where.port), timeout=10) as connection:
        connection.sendall("\r\n".join(request).encode())
        answer = b"".join(iter(lambda: connection.recv(65536), b""))
    status, *fields = answer.partition(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
    named = [field.partition(": ") for field in fields]
    return int(status.split()[1]), [value for name, _, value in named if name.lower() == "allow"]


async def test_a_real_server_sends_one_allow_field(app: FastAPI, served: str) -> None:
    refused = {
        (method, address): (405, [allow_of(taken)])
        for address, taken in methods_by_address(app).items()
        for method in METHODS
        if method not in taken
    }
    answers = {
        (method, address): status_and_allow(served, method, address) for method, address in refused
    }
    assert answers == refused
