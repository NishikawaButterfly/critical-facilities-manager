"""``cfm check-evidence`` compares what the database records with the evidence directory."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from cfm.cli import main
from cfm.config import get_settings
from cfm.evidence import EvidenceStore

from .conftest import create_hierarchy, create_punch_item

pytestmark = pytest.mark.anyio

type Check = Callable[..., tuple[int, list[str]]]
"""Runs the command, and returns its exit code and the lines it prints."""


@pytest.fixture
def check(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Check]:
    monkeypatch.setenv("CFM_DATABASE_URL", app.state.settings.database_url)
    monkeypatch.setenv("CFM_EVIDENCE_DIR", str(app.state.settings.evidence_dir))

    def run(*options: str) -> tuple[int, list[str]]:
        get_settings.cache_clear()
        try:
            code = main(["check-evidence", *options])
        except SystemExit as stopped:
            # It would take the event loop of the test with it.
            pytest.fail(f"the command stopped with {stopped.code}")
        return code, capsys.readouterr().out.splitlines()

    yield run
    get_settings.cache_clear()


@pytest.fixture
def store(app: FastAPI) -> EvidenceStore:
    found: EvidenceStore = app.state.evidence_store
    return found


async def _item_with(client: AsyncClient, *contents: bytes) -> tuple[str, list[str]]:
    """A punch item with one file for each content, and the hashes of the files."""
    hierarchy = await create_hierarchy(client)
    item = await create_punch_item(client, location_id=hierarchy["room"]["id"])
    hashes = []
    for content in contents:
        attached = await client.post(
            f"/api/v1/punch-items/{item['id']}/evidence-files",
            files={"file": ("record.txt", content, "text/plain")},
        )
        assert attached.status_code == 201, attached.text
        body: dict[str, Any] = attached.json()
        hashes.append(body["evidence_object"]["sha256"])
    return item["id"], hashes


async def test_a_directory_with_every_file_passes(client: AsyncClient, check: Check) -> None:
    await _item_with(client, b"first", b"second")
    for options in ([], ["--read"]):
        code, told = check(*options)
        assert code == 0
        assert len(told) == 1
        assert told[0].startswith("2 files recorded: 2 found, 0 missing, 0 damaged, 0 unreadable.")


async def test_a_file_that_is_lost_or_changed_is_named_with_its_record(
    client: AsyncClient, store: EvidenceStore, check: Check
) -> None:
    item, (lost, cut, altered) = await _item_with(client, b"lost", b"cut short", b"altered")
    store.object_path(lost).unlink()
    store.object_path(cut).write_bytes(b"cut")
    store.object_path(altered).write_bytes(b"ALTERED")

    code, told = check()
    assert code == 1
    assert sorted(told[:-1]) == [
        f"damaged {cut} (3 bytes in place of 9): punch item {item}",
        f"missing {lost}: punch item {item}",
    ]
    assert told[-1].startswith("3 files recorded: 1 found, 1 missing, 1 damaged, 0 unreadable.")
    assert "--read" in told[-1]

    code, told = check("--read")
    assert code == 1
    assert f"damaged {altered} (other content): punch item {item}" in told
    assert told[-1].startswith("3 files recorded: 0 found, 1 missing, 2 damaged, 0 unreadable.")


async def test_a_file_without_a_record_is_listed_and_does_no_harm(
    client: AsyncClient, store: EvidenceStore, check: Check
) -> None:
    await _item_with(client, b"first")
    orphan = store.write([b"stored, and then the service stopped"])
    broken = store.root / "incoming" / "broken.part"
    broken.write_bytes(b"half")
    an_hour_ago = time.time() - 3600
    os.utime(broken, (an_hour_ago, an_hour_ago))
    (store.root / "incoming" / "under-way.part").write_bytes(b"an upload that is being written")
    misplaced = store.root / "objects" / orphan.sha256
    misplaced.write_bytes(b"a copy at the wrong place")

    code, told = check()
    assert code == 0
    place = f"objects/{orphan.sha256[:2]}/{orphan.sha256[2:4]}/{orphan.sha256}"
    assert sorted(told[:-1]) == [
        "unexpected incoming/broken.part (4 bytes)",
        f"unexpected objects/{orphan.sha256} (25 bytes)",
        f"unrecorded {place} (36 bytes)",
    ]
    assert "1 file unrecorded, 2 unexpected" in told[-1]


async def test_a_directory_that_is_gone_misses_every_file_and_is_not_made(
    client: AsyncClient, store: EvidenceStore, check: Check
) -> None:
    await _item_with(client, b"first", b"second")
    store.root.rename(store.root.with_name("away"))
    code, told = check()
    assert code == 1
    assert told[-1].startswith("2 files recorded: 0 found, 2 missing, 0 damaged, 0 unreadable.")
    assert not store.root.exists()


async def test_a_file_that_cannot_be_read_is_not_called_lost(
    client: AsyncClient,
    store: EvidenceStore,
    check: Check,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item, (stored,) = await _item_with(client, b"first")
    known = store.object_path(stored)
    opened = Path.open

    def refuse(self: Path, *arguments: Any, **options: Any) -> Any:
        if self == known:
            raise PermissionError(13, "Permission denied", str(self))
        return opened(self, *arguments, **options)

    monkeypatch.setattr(Path, "open", refuse)
    code, told = check("--read")
    assert code == 1
    assert told[0] == f"unreadable {stored} (Permission denied): punch item {item}"


async def test_a_file_on_two_records_names_both(
    client: AsyncClient, store: EvidenceStore, check: Check
) -> None:
    first, (stored,) = await _item_with(client, b"the same")
    hierarchy = await create_hierarchy(client, "B")
    second = await create_punch_item(client, location_id=hierarchy["room"]["id"])
    files = {"file": ("copy.txt", b"the same", "text/plain")}
    await client.post(f"/api/v1/punch-items/{second['id']}/evidence-files", files=files)
    store.object_path(stored).unlink()
    _, told = check()
    assert told[0] == f"missing {stored}: punch item {first}, punch item {second['id']}"
