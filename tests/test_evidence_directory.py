"""The evidence directory has to be usable when the application starts and while it runs."""

from __future__ import annotations

import logging
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response

from cfm.config import Settings
from cfm.evidence import EvidenceStoreError
from cfm.main import create_app

from .conftest import ACTOR, create_hierarchy, create_punch_item

pytestmark = pytest.mark.anyio

CONTENT = b"torque record of the busbar joints"
HEALTH = "/api/v1/health"
MEBIBYTE = 1024 * 1024


@asynccontextmanager
async def _started(database_url: str, evidence_dir: Path) -> AsyncIterator[FastAPI]:
    settings = Settings(_env_file=None, database_url=database_url, evidence_dir=evidence_dir)
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


async def _attach(client: AsyncClient, item: dict[str, Any], content: bytes = CONTENT) -> Response:
    files = {"file": ("torque.txt", content, "text/plain")}
    return await client.post(f"/api/v1/punch-items/{item['id']}/evidence-files", files=files)


def _files(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file()]


@pytest.fixture
def store(app: FastAPI) -> Path:
    return Path(app.state.settings.evidence_dir)


@pytest.fixture
async def item(client: AsyncClient) -> dict[str, Any]:
    hierarchy = await create_hierarchy(client)
    return await create_punch_item(client, location_id=hierarchy["room"]["id"])


@pytest.mark.parametrize("taken", ["", "incoming", "objects"])
async def test_the_application_does_not_start_with_a_directory_it_cannot_use(
    app: FastAPI, tmp_path: Path, taken: str
) -> None:
    directory = tmp_path / "elsewhere"
    if taken:
        directory.mkdir()
    (directory / taken).write_text("a file where a directory has to be", encoding="utf-8")
    with pytest.raises(EvidenceStoreError, match="CFM_EVIDENCE_DIR") as refused:
        async with _started(app.state.settings.database_url, directory):
            pass
    assert "elsewhere" in str(refused.value)


async def test_a_new_directory_is_ready_when_the_application_starts(
    app: FastAPI, tmp_path: Path
) -> None:
    directory = tmp_path / "srv" / "evidence"
    async with _started(app.state.settings.database_url, directory):
        assert (directory / "objects").is_dir()
        assert _files(directory) == []


async def test_a_directory_without_the_stored_files_is_refused(
    app: FastAPI, client: AsyncClient, item: dict[str, Any], tmp_path: Path
) -> None:
    assert (await _attach(client, item)).status_code == 201
    unmounted = tmp_path / "unmounted"
    unmounted.mkdir()
    with pytest.raises(EvidenceStoreError, match="the database records stored files"):
        async with _started(app.state.settings.database_url, unmounted):
            pass
    assert list(unmounted.iterdir()) == []
    # The way to start without the files, if they are lost.
    (unmounted / "objects").mkdir()
    async with _started(app.state.settings.database_url, unmounted):
        pass


async def test_health_answers_for_the_evidence_directory(
    client: AsyncClient, store: Path, caplog: pytest.LogCaptureFixture
) -> None:
    healthy = await client.get(HEALTH)
    assert healthy.status_code == 200
    assert healthy.json()["evidence"] == "ok"
    assert _files(store) == []

    store.rename(store.with_name("away"))
    caplog.clear()
    refused = await client.get(HEALTH)
    assert refused.status_code == 503
    assert refused.headers["content-type"] == "application/problem+json"
    assert refused.json()["error_code"] == "evidence.store_unavailable"
    assert store.parent.name not in refused.text
    (told,) = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert str(store) in told.getMessage()

    store.with_name("away").rename(store)
    assert (await client.get(HEALTH)).status_code == 200


async def test_an_upload_does_not_start_another_store(
    client: AsyncClient, item: dict[str, Any], store: Path
) -> None:
    assert (await _attach(client, item)).status_code == 201
    store.rename(store.with_name("away"))
    refused = await _attach(client, item, b"another record")
    assert refused.status_code == 503, refused.text
    assert refused.json()["error_code"] == "evidence.store_unavailable"
    assert not store.exists()

    store.with_name("away").rename(store)
    assert (await _attach(client, item, b"another record")).status_code == 201
    listed = await client.get(f"/api/v1/punch-items/{item['id']}/evidence-files", headers=ACTOR)
    assert len(listed.json()) == 2


async def test_an_upload_that_cannot_be_written_says_so(
    client: AsyncClient,
    item: dict[str, Any],
    store: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(*_: Path) -> Path:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(Path, "replace", refuse)
        refused = await _attach(client, item)
    assert refused.status_code == 503, refused.text
    assert refused.json()["error_code"] == "evidence.store_unavailable"
    assert "No space left on device" in caplog.text
    assert _files(store) == []
    assert (await _attach(client, item)).status_code == 201


@pytest.mark.parametrize(("free", "status"), [(25 * MEBIBYTE, 200), (25 * MEBIBYTE - 1, 503)])
async def test_health_wants_room_for_one_upload(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, free: int, status: int
) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free))
    assert (await client.get(HEALTH)).status_code == status
