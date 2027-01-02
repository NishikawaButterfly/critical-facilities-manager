"""An address with one more slash is unknown, and no redirect names a scheme or a host.

The router can answer such an address with a redirect to an absolute address,
built from the Host header and from the scheme that the server saw. A client
that follows it sends its token and its body there, over plain HTTP when the
server does not know that the proxy in front speaks HTTPS.

The addresses come from the routes of the application, so a new one is held to
this without a change here.
"""

from __future__ import annotations

import re
import socket
from collections.abc import AsyncIterator, Iterator
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select

from cfm.models import EvidenceObject
from cfm.ratelimit import AuthRateLimiter
from cfm.web import WEB_DIR, WEB_INDEX, WEB_PREFIX

from .conftest import ACTOR, ADMIN, build_app, serve

pytestmark = pytest.mark.anyio

WRONG = {"Authorization": "Bearer wrong"}
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
DOCUMENTATION = ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json")
# Each of them is the directory of the page, without a slash at the end.
THE_PAGE_AS_A_DIRECTORY = (f"{WEB_PREFIX}/%2e", f"{WEB_PREFIX}/locales/%2e%2e")


@pytest.fixture(params=["/api/v1", f"{WEB_PREFIX}/api"])
async def app(database_url: str, request: pytest.FixtureRequest) -> AsyncIterator[FastAPI]:
    """The application with its documentation, its API beside the page and below it."""
    async with build_app(
        database_url,
        api_prefix=request.param,
        docs_enabled=True,
        auth_max_failures=0,
        evidence_max_mb=1,
    ) as application:
        yield application


def client_of(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://cfm.example")


def prefix_of(app: FastAPI) -> str:
    return str(app.state.settings.api_prefix)


def routes_of(app: FastAPI) -> dict[str, set[str]]:
    """The methods of each address of a route, with an unknown record for each parameter."""
    found: dict[str, set[str]] = {}
    for route in iter_route_contexts(app.routes):
        if route.methods:
            address = re.sub(r"\{\w+\}", "unknown", str(route.path))
            found.setdefault(address, set()).update(route.methods)
    assert {"/", f"{WEB_PREFIX}/config.json", *DOCUMENTATION} < set(found)
    return found


def api_addresses(app: FastAPI) -> list[str]:
    addresses = sorted(path for path in routes_of(app) if path.startswith(f"{prefix_of(app)}/"))
    assert f"{prefix_of(app)}/maintenance-orders/unknown/evidence-files" in addresses
    return addresses


def page_files() -> set[str]:
    return {
        f"{WEB_PREFIX}/{path.relative_to(WEB_DIR).as_posix()}"
        for path in WEB_DIR.rglob("*")
        if path.is_file()
    }


def unknown_like(address: str, parent: str) -> str:
    """An address directly under ``parent`` that nothing answers, as long as ``address``."""
    return f"{parent}/".ljust(len(address), "x")


def told(response: Response, address: str) -> tuple[int, list[tuple[str, str]], Any]:
    """The status, the headers and the body of an answer, without the address it repeats."""
    body = response.content.replace(address.encode(), b"<address>")
    return response.status_code, sorted(response.headers.multi_items()), body


async def test_no_answer_names_a_scheme_and_a_host(app: FastAPI) -> None:
    requests = {
        (method, f"{address}{end}")
        for address, methods in routes_of(app).items()
        for method in methods | {"GET"}
        for end in ("", "/", "//", "?limit=1", "/?limit=1")
    }
    others = {WEB_PREFIX, WEB_INDEX, *THE_PAGE_AS_A_DIRECTORY, *page_files()}
    requests |= {
        (method, f"{address}{end}")
        for address in others
        for method in METHODS
        for end in ("", "/", "?lang=de")
    }
    absolute, relative = {}, set()
    async with client_of(app) as client:
        for method, address in sorted(requests):
            answer = await client.request(method, address, headers=ADMIN)
            location = answer.headers.get("Location")
            if location is None:
                continue
            if urlsplit(location).scheme or urlsplit(location).netloc:
                absolute[f"{method} {address}"] = location
            else:
                relative.add(location)
    assert absolute == {}
    assert relative == {WEB_INDEX}


@pytest.mark.parametrize("headers", [{}, WRONG, ADMIN], ids=["no token", "wrong token", "admin"])
async def test_an_api_address_with_one_more_slash_is_unknown(
    app: FastAPI, headers: dict[str, str]
) -> None:
    """Below the page an unknown address is the page's to refuse: 405 to all but GET and HEAD."""
    prefix = prefix_of(app)
    found = {}
    async with client_of(app) as client:
        for address in api_addresses(app):
            slashed = f"{address}/"
            unknown = unknown_like(slashed, prefix)
            for method in METHODS:
                expected = told(await client.request(method, unknown, headers=headers), unknown)
                refused = method not in {"GET", "HEAD"} and prefix.startswith(WEB_PREFIX)
                assert expected[0] == (405 if refused else 404)
                assert ("content-type", "application/problem+json") in expected[1]
                answer = told(await client.request(method, slashed, headers=headers), slashed)
                if answer != expected:
                    found[f"{method} {slashed}"] = (answer, expected)
    assert found == {}


async def test_the_documentation_with_one_more_slash_is_unknown(app: FastAPI) -> None:
    found = {}
    async with client_of(app) as client:
        for address in DOCUMENTATION:
            slashed = f"{address}/"
            unknown = unknown_like(slashed, "")
            for method in METHODS:
                expected = told(await client.request(method, unknown), unknown)
                assert expected[0] == 404
                answer = told(await client.request(method, slashed), slashed)
                if answer != expected:
                    found[f"{method} {slashed}"] = (answer, expected)
    assert found == {}


async def test_one_more_slash_neither_counts_a_failure_nor_meets_a_lockout(app: FastAPI) -> None:
    app.state.auth_limiter = AuthRateLimiter(
        max_failures=1, window_seconds=60, lockout_seconds=300, clock=lambda: 1_000.0
    )
    me = f"{prefix_of(app)}/me"
    slashed = [f"{address}/" for address in api_addresses(app)]
    async with client_of(app) as client:
        open_to_it = {(await client.get(path, headers=WRONG)).status_code for path in slashed}
        assert (await client.get(me, headers=ACTOR)).status_code == 200
        assert (await client.get(me, headers=WRONG)).status_code == 401
        assert (await client.get(me, headers=ACTOR)).status_code == 429
        locked_out = {(await client.get(path, headers=ACTOR)).status_code for path in slashed}
    assert (open_to_it, locked_out) == ({404}, {404})


@pytest.mark.parametrize("size", [3, 3 * 1024 * 1024], ids=["a file", "a file over the limit"])
async def test_an_upload_with_one_more_slash_is_not_taken(app: FastAPI, size: int) -> None:
    slashed = f"{prefix_of(app)}/maintenance-orders/unknown/evidence-files/"
    unknown = unknown_like(slashed, prefix_of(app))
    files = {"file": ("reading.txt", b"x" * size, "text/plain")}
    async with client_of(app) as client:
        answer = told(await client.post(slashed, files=files, headers=ACTOR), slashed)
        expected = told(await client.post(unknown, files=files, headers=ACTOR), unknown)
    assert answer == expected
    with app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(EvidenceObject)) == 0


@pytest.mark.parametrize("query", ["", "?lang=de"], ids=["no query", "a query"])
async def test_the_page_without_its_slash_answers_as_the_root(app: FastAPI, query: str) -> None:
    async with client_of(app) as client:
        root = told(await client.get(f"/{query}"), "/")
        assert (root[0], dict(root[1])["location"]) == (307, WEB_INDEX)
        for method in METHODS:
            page = await client.request(method, f"{WEB_PREFIX}{query}")
            if method in {"GET", "HEAD"}:
                assert told(page, WEB_PREFIX) == root
            else:
                refused = await client.request(method, f"/{query}")
                assert (page.status_code, refused.status_code) == (405, 405)
                assert "Location" not in page.headers


@pytest.fixture(params=["httptools", "h11"])
def served(app: FastAPI, request: pytest.FixtureRequest) -> Iterator[str]:
    """A real server, with each of the two HTTP implementations of uvicorn."""
    with serve(app, http=request.param) as base_url:
        yield base_url


def status_and_location(
    base_url: str, method: str, address: str, scheme: str
) -> tuple[int, str | None]:
    """What the bytes of an answer say to a client behind a proxy that names ``scheme``."""
    lines = [
        f"{method} {address} HTTP/1.1",
        "Host: cfm.example",
        f"X-Forwarded-Proto: {scheme}",
        "X-Forwarded-Host: proxy.example",
        f"Authorization: {ACTOR['Authorization']}",
        "Content-Length: 0",
        "Connection: close",
    ]
    where = urlsplit(base_url)
    assert where.hostname and where.port
    with socket.create_connection((where.hostname, where.port), timeout=10) as connection:
        connection.sendall("\r\n".join([*lines, "", ""]).encode())
        answer = b"".join(iter(lambda: connection.recv(65536), b""))
    status, *fields = answer.partition(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
    named = dict(field.split(": ", 1) for field in fields)
    return int(status.split()[1]), named.get("location")


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_a_real_server_sends_no_absolute_location(
    app: FastAPI, served: str, scheme: str
) -> None:
    prefix = prefix_of(app)
    refused = 405 if prefix.startswith(WEB_PREFIX) else 404
    expected = {
        ("GET", f"{prefix}/locations/?limit=5"): (404, None),
        ("HEAD", f"{prefix}/locations/"): (404, None),
        ("POST", f"{prefix}/locations/"): (refused, None),
        ("PATCH", f"{prefix}/locations/1/"): (refused, None),
        ("POST", f"{prefix}/maintenance-orders/x/evidence-files/"): (refused, None),
        ("GET", "/docs/"): (404, None),
        ("GET", "/"): (307, WEB_INDEX),
        ("GET", WEB_PREFIX): (307, WEB_INDEX),
        ("HEAD", WEB_PREFIX): (307, WEB_INDEX),
        ("POST", WEB_PREFIX): (405, None),
        # A client that follows a path as it is written sends the dots too.
        ("GET", f"{WEB_PREFIX}/."): (307, WEB_INDEX),
        ("GET", f"{WEB_PREFIX}/locales/.."): (307, WEB_INDEX),
        ("GET", WEB_INDEX): (200, None),
    }
    answers = {
        (method, address): status_and_location(served, method, address, scheme)
        for method, address in expected
    }
    assert answers == expected
