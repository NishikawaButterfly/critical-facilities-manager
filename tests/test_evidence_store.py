"""The content-addressed evidence store.

Objects are files named by the SHA-256 of their content under sharded
prefix directories, written exactly once (identical content deduplicates),
and re-hashed on every read so corruption is refused instead of served.
Paths are taken from the store's own public surface (``root`` /
``object_path``) because on Windows the store normalizes deep roots to
extended-length form.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from cfm import evidence
from cfm.evidence import EvidenceIntegrityError, EvidenceStore, EvidenceStoreError

from .conftest import ready_store

CONTENT = b"thermal image of the UPS output breaker after the load test"


def stored_files(store: EvidenceStore) -> list[Path]:
    return [path for path in store.root.rglob("*") if path.is_file()]


def test_write_records_the_sha256_of_the_content(tmp_path: Path) -> None:
    store = ready_store(tmp_path)
    stored = store.write([CONTENT])
    assert stored.sha256 == hashlib.sha256(CONTENT).hexdigest()
    assert stored.size_bytes == len(CONTENT)
    assert stored.deduplicated is False


def test_objects_land_on_sharded_paths(tmp_path: Path) -> None:
    store = ready_store(tmp_path)
    stored = store.write([CONTENT])
    path = store.object_path(stored.sha256)
    assert path.is_file()
    assert path.read_bytes() == CONTENT
    assert path.parent.name == stored.sha256[2:4]
    assert path.parent.parent.name == stored.sha256[:2]


def test_read_verified_returns_the_original_bytes(tmp_path: Path) -> None:
    store = ready_store(tmp_path)
    stored = store.write([CONTENT[:10], CONTENT[10:]])
    assert store.read_verified(stored.sha256) == CONTENT


def test_identical_content_is_stored_once(tmp_path: Path) -> None:
    store = ready_store(tmp_path)
    first = store.write([CONTENT])
    second = store.write([CONTENT])
    assert second.sha256 == first.sha256
    assert second.deduplicated is True
    assert stored_files(store) == [store.object_path(first.sha256)]


def test_read_verified_refuses_a_corrupted_object(tmp_path: Path) -> None:
    store = ready_store(tmp_path)
    stored = store.write([CONTENT])
    path = store.object_path(stored.sha256)
    corrupted = bytearray(path.read_bytes())
    corrupted[0] ^= 0xFF
    path.write_bytes(bytes(corrupted))
    with pytest.raises(EvidenceIntegrityError, match=stored.sha256):
        store.read_verified(stored.sha256)


def test_read_verified_refuses_a_missing_object(tmp_path: Path) -> None:
    store = ready_store(tmp_path)
    absent = hashlib.sha256(b"never stored").hexdigest()
    with pytest.raises(EvidenceIntegrityError, match=absent):
        store.read_verified(absent)


def test_a_failed_write_leaves_no_partial_files(tmp_path: Path) -> None:
    store = ready_store(tmp_path)

    def exploding_chunks() -> Iterator[bytes]:
        yield CONTENT
        raise OSError("connection dropped mid-upload")

    with pytest.raises(OSError, match="mid-upload"):
        store.write(exploding_chunks())
    assert stored_files(store) == []


def test_a_duplicate_write_never_touches_the_existing_object(tmp_path: Path) -> None:
    """Write-once: a stored object's bytes are never rewritten in place."""
    store = ready_store(tmp_path)
    stored = store.write([CONTENT])
    path = store.object_path(stored.sha256)
    before = path.stat().st_mtime_ns
    again = store.write([CONTENT])
    assert again.deduplicated is True
    assert path.stat().st_mtime_ns == before


def test_a_deduplicated_write_syncs_the_directory_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer that finds the object may be ahead of the one that made it.

    The first may not have flushed the directory yet, and the second commits a
    row for the object all the same.
    """
    synced: list[Path] = []
    monkeypatch.setattr(evidence, "_fsync_directory", synced.append)
    store = ready_store(tmp_path)
    shard = store.object_path(store.write([CONTENT]).sha256).parent
    assert synced == [shard]
    assert store.write([CONTENT]).deduplicated is True
    assert synced == [shard, shard]


def test_a_rename_that_loses_to_the_same_content_is_a_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses one of two renames to the same name at the same moment."""

    def lose(self: Path, target: Path) -> Path:
        target.write_bytes(self.read_bytes())
        raise PermissionError(5, "Access is denied")

    store = ready_store(tmp_path)
    monkeypatch.setattr(Path, "replace", lose)
    stored = store.write([CONTENT])
    assert stored.deduplicated is True
    assert stored_files(store) == [store.object_path(stored.sha256)]


def test_a_rename_that_is_refused_without_an_object_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Path) -> Path:
        raise PermissionError(13, "Permission denied")

    store = ready_store(tmp_path)
    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError):
        store.write([CONTENT])
    assert stored_files(store) == []


def _other_bytes(_: Path) -> bytes:
    return b"other bytes"


def _unreadable(_: Path) -> bytes:
    raise OSError(5, "Input/output error")


@pytest.mark.parametrize(
    ("read", "reason"),
    [(_other_bytes, "came back with other bytes"), (_unreadable, "Input/output error")],
)
def test_the_check_reads_what_it_wrote_and_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: Callable[[Path], bytes], reason: str
) -> None:
    store = ready_store(tmp_path)
    monkeypatch.setattr(Path, "read_bytes", read)
    with pytest.raises(EvidenceStoreError, match=reason):
        store.check()
    assert stored_files(store) == []
