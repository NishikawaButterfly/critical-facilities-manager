"""The commands of the reverse-proxy chapter, run as they are written.

Which client a failed authentication counts against depends on uvicorn as well
as on the application, and the chapter says which options to start uvicorn with.
"""

from __future__ import annotations

import logging
import re
import shlex
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from uvicorn.main import main as uvicorn_command

from cfm.config import Settings
from cfm.main import create_app

from .conftest import serve

CHAPTER = Path(__file__).parents[1] / "docs" / "admin-guide" / "09-reverse-proxy.md"
PROXIED = re.compile(r"^\$ python -m uvicorn (.+)\nCFM_TRUSTED_PROXY=true$", re.MULTILINE)
COMMANDS = PROXIED.findall(CHAPTER.read_text(encoding="utf-8"))

CLIENT = "198.51.100.50"
SOMEBODY_ELSE = "203.0.113.1"


def attempt(base_url: str, client: str, trailer: str | None = None) -> int:
    """The answer to a bad token that a proxy passes on for ``client``.

    ``trailer`` is an ``X-Forwarded-For`` field that the client sent after the
    body of its request. It goes out with the rest in one piece: uvicorn has to
    find it before the application reads the headers.
    """
    request = [
        "GET /api/v1/me HTTP/1.1",
        "Host: cfm.example",
        "Connection: close",
        "Authorization: Bearer wrong",
        f"X-Forwarded-For: {client}",
    ]
    if trailer is not None:
        request += ["Transfer-Encoding: chunked", "", "1", "x", "0", f"X-Forwarded-For: {trailer}"]
    where = urlsplit(base_url)
    assert where.hostname and where.port
    with socket.create_connection((where.hostname, where.port), timeout=10) as connection:
        connection.sendall("\r\n".join([*request, "", ""]).encode())
        answer = b"".join(iter(lambda: connection.recv(4096), b""))
    return int(answer.split()[1])


def test_the_chapter_has_a_command_for_each_place_of_the_proxy() -> None:
    assert len(COMMANDS) == 2


@contextmanager
def started_with(command: str, database_url: str, evidence_dir: Path) -> Iterator[str]:
    """Serve the application with the options of a command, and three failures allowed."""
    given = uvicorn_command.make_context("uvicorn", shlex.split(command)).params
    options = {name: given[name] for name in ("http", "proxy_headers", "forwarded_allow_ips")}
    settings = Settings(
        database_url=database_url,
        db_auto_upgrade=True,
        docs_enabled=False,
        evidence_dir=evidence_dir,
        trusted_proxy=True,
        auth_max_failures=3,
    )
    with serve(create_app(settings), **options) as base_url:
        yield base_url


@pytest.mark.parametrize("command", COMMANDS)
def test_a_client_cannot_name_its_source_in_a_trailer(
    database_url: str, tmp_path: Path, command: str
) -> None:
    with started_with(command, database_url, tmp_path / "evidence") as base_url:
        answers = [attempt(base_url, CLIENT, SOMEBODY_ELSE) for _ in range(4)]
        assert answers == [401, 401, 401, 429]
        assert attempt(base_url, SOMEBODY_ELSE) == 401


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    ("entry", "address"),
    [(CLIENT + ":{}", CLIENT), ("[2001:db8::7]:{}", "2001:db8::7")],
    ids=["ipv4", "ipv6"],
)
def test_the_connections_of_one_client_count_together(
    database_url: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    command: str,
    entry: str,
    address: str,
) -> None:
    """A proxy may append the port of the connection. It is not part of the client."""
    caplog.set_level(logging.WARNING, logger="cfm.ratelimit")
    with started_with(command, database_url, tmp_path / "evidence") as base_url:
        answers = [attempt(base_url, entry.format(port)) for port in range(40001, 40005)]
        assert answers == [401, 401, 401, 429]
        assert attempt(base_url, f"{SOMEBODY_ELSE}:40001") == 401
    (lockout,) = [record for record in caplog.records if record.name == "cfm.ratelimit"]
    assert f"source {address} for" in lockout.getMessage()
