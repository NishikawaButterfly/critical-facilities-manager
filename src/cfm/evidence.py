"""Content-addressed, write-once store for evidence files.

An object's path is the SHA-256 of its content under two levels of prefix
directories (``objects/ab/cd/abcd…``), so the store never needs an index
of its own and identical uploads deduplicate by construction. Uploads are
hashed while they stream into a temporary file that is flushed and fsynced
*before* it is atomically renamed onto its final path — callers store the
bytes first and commit the database row referencing the hash afterwards,
so a committed row always points at durable content. A crash between the
two steps leaves at most an orphaned object, which is harmless: it is
invisible without a row, and a retried upload lands on the same path.

Objects are write-once: once a hash exists it is never rewritten (a
concurrent duplicate write is benign because both writers carry, by
construction, identical bytes). Reads recompute the hash and refuse to
return content that no longer matches it — bit rot or tampering surfaces
as an error, never as silently wrong bytes.

This module is the only place that touches the object filesystem, and the
rest of the application depends only on the small :class:`EvidenceStore`
surface, so an S3-compatible remote backend can replace the local directory
later without touching callers. That remote backend is documented future work,
deliberately not built yet.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

READ_CHUNK_BYTES = 1024 * 1024
OBJECT_NAME = re.compile(r"[0-9a-f]{64}")
PART_SUFFIX = ".part"
"""Of an upload until all of it is written."""
CHECK_SUFFIX = ".check"
"""Of the few bytes with which the store is tried."""


class EvidenceIntegrityError(Exception):
    """A stored object is missing or its bytes no longer match its hash."""


class EvidenceStoreError(Exception):
    """The evidence directory cannot take a file and give it back.

    The message has the path of the directory, so it is for the log and not for
    a response.
    """


@dataclass(frozen=True)
class StoredObject:
    """What one completed write established about the stored content."""

    sha256: str
    size_bytes: int
    deduplicated: bool
    """True when the content already existed and no new object was written."""


@dataclass(frozen=True)
class FoundFile:
    """One file in the evidence directory, whoever put it there."""

    place: str
    """Its path below the directory, with forward slashes."""
    size_bytes: int
    sha256: str | None
    """The hash of the object that belongs at this place, or ``None`` if none does."""
    modified: float
    """When it was last written, in seconds since the epoch."""
    temporary: bool
    """Named like the files that an upload or a check of the store writes and removes."""


class EvidenceStore:
    """A content-addressed object store rooted at one local directory."""

    def __init__(self, root: Path) -> None:
        self._root = _storage_root(root)
        self._objects = self._root / "objects"
        self._incoming = self._root / "incoming"

    @property
    def root(self) -> Path:
        """The normalized store root (extended-length form on Windows)."""
        return self._root

    def object_path(self, sha256_hex: str) -> Path:
        """Where the object for this hash lives (or would live) on disk.

        Exposed for operators and tests; the API never hands out paths.
        """
        return self._objects / sha256_hex[:2] / sha256_hex[2:4] / sha256_hex

    def prepare(self, *, has_files: bool) -> None:
        """Make the store ready for use, or say why it cannot be.

        ``has_files`` says that the database records stored files. The directory
        of the objects has to exist then. Without it, the store is at another
        place, or its volume is not mounted, and a new empty store would hide that.
        """
        if has_files and not self._objects.is_dir():
            raise self.unusable(
                "it holds no files, and the database records stored files. Look for a wrong "
                "path, a volume that is not mounted, or a restore without the evidence. If the "
                f"files are lost, create {_readable(self._objects)} to start without them"
            )
        try:
            self._objects.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise self.unusable(error) from error
        self.check()

    def check(self, *, room_for: int = 0) -> None:
        """Store a few bytes the way of an upload, read them back and remove them.

        ``room_for`` is the size of a file for which the volume has to have room.
        Raises :class:`EvidenceStoreError` if any of it fails.
        """
        self._require_objects()
        content = uuid4().bytes
        name = f"{uuid4()}{CHECK_SUFFIX}"
        incoming, stored = self._incoming / name, self._objects / name
        try:
            self._incoming.mkdir(exist_ok=True)
            incoming.write_bytes(content)
            incoming.replace(stored)
            returned = stored.read_bytes()
            stored.unlink()
            free = shutil.disk_usage(self._objects).free
        except OSError as error:
            for left in (incoming, stored):
                with suppress(OSError):
                    left.unlink(missing_ok=True)
            raise self.unusable(error) from error
        if returned != content:
            raise self.unusable("a file came back with other bytes than it was stored with")
        if free < room_for:
            raise self.unusable(
                f"its volume has {free} bytes free, and one upload can have {room_for}"
            )

    def _require_objects(self) -> None:
        """Refuse to go on without the directory of the objects.

        :meth:`prepare` made it. If it is gone, so is the volume of the store, and
        a file written now would land on the disk below it.
        """
        if not self._objects.is_dir():
            raise self.unusable(
                f"{_readable(self._objects)} was there when the application started and is "
                "gone now. Its volume may not be mounted"
            )

    def unusable(self, reason: str | OSError) -> EvidenceStoreError:
        """The error that says, for the log, why the directory cannot be used."""
        if isinstance(reason, OSError):
            reason = _said(reason)
        directory = _readable(self._root)
        return EvidenceStoreError(
            f"The evidence directory {directory} (CFM_EVIDENCE_DIR) cannot be used: {reason}."
        )

    def write(self, chunks: Iterable[bytes]) -> StoredObject:
        """Hash ``chunks`` while streaming them into the store.

        The temporary file is fsynced before the atomic rename, so once
        this returns the content is durable under its hash. If the final
        path already exists the temporary file is discarded unread —
        write-once semantics, and deduplication for free. The directory is
        flushed then too: another writer may have renamed the object into
        it a moment ago and not have flushed it yet. Any error while
        consuming ``chunks`` (including a caller aborting an oversized
        upload mid-stream) removes the partial file and re-raises.
        """
        self._require_objects()
        self._incoming.mkdir(exist_ok=True)
        temp_path = self._incoming / f"{uuid4()}{PART_SUFFIX}"
        digest = hashlib.sha256()
        size_bytes = 0
        try:
            with temp_path.open("wb") as handle:
                for chunk in chunks:
                    digest.update(chunk)
                    size_bytes += len(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            sha256_hex = digest.hexdigest()
            final_path = self.object_path(sha256_hex)
            deduplicated = final_path.exists()
            if deduplicated:
                temp_path.unlink()
            else:
                final_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    temp_path.replace(final_path)
                except PermissionError:
                    # Windows refuses the rename while another writer makes the same one.
                    if not final_path.exists():
                        raise
                    temp_path.unlink()
                    deduplicated = True
            _fsync_directory(final_path.parent)
            return StoredObject(sha256_hex, size_bytes, deduplicated=deduplicated)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise

    def size_of(self, sha256_hex: str) -> int | None:
        """The size of the object on disk, or ``None`` if it is not there."""
        try:
            return self.object_path(sha256_hex).stat().st_size
        except (FileNotFoundError, NotADirectoryError):
            return None

    def files(self) -> Iterator[FoundFile]:
        """Every file below the directory of the store."""
        for directory, subdirectories, names in os.walk(self._root):
            subdirectories.sort()
            for name in sorted(names):
                path = Path(directory) / name
                try:
                    status = path.stat()
                except FileNotFoundError:
                    # An upload ended in the meantime and took its file away.
                    continue
                belongs = OBJECT_NAME.fullmatch(name) and path == self.object_path(name)
                yield FoundFile(
                    place=path.relative_to(self._root).as_posix(),
                    size_bytes=status.st_size,
                    sha256=name if belongs else None,
                    modified=status.st_mtime,
                    temporary=path.suffix in {PART_SUFFIX, CHECK_SUFFIX},
                )

    def read_verified(self, sha256_hex: str) -> bytes:
        """The object's bytes, re-hashed and compared before they leave.

        Verification happens on the whole content *before* anything is
        returned, rather than while streaming to the client: a stream can
        only detect a mismatch after the corrupted bytes have already been
        sent with a success status. The buffering this costs is bounded by
        the upload size cap, because only capped content ever enters the
        store. A missing or mismatching object raises
        :class:`EvidenceIntegrityError`; it is the caller's job to turn
        that into a clear server error instead of serving wrong bytes.
        """
        path = self.object_path(sha256_hex)
        if not path.is_file():
            raise EvidenceIntegrityError(f"Evidence object {sha256_hex} is missing from the store.")
        digest = hashlib.sha256()
        content = bytearray()
        with path.open("rb") as handle:
            while chunk := handle.read(READ_CHUNK_BYTES):
                digest.update(chunk)
                content.extend(chunk)
        actual = digest.hexdigest()
        if actual != sha256_hex:
            raise EvidenceIntegrityError(
                f"Evidence object {sha256_hex} failed verification: its content "
                f"hashes to {actual}. The object is corrupted and will not be served."
            )
        return bytes(content)


def _storage_root(root: Path) -> Path:
    """The store root as an absolute path — extended-length on Windows.

    An object path appends two shard directories and a 64-character hash to
    the root, which pushes a deep root past the legacy 260-character Windows
    path limit; the ``\\\\?\\`` prefix opts file operations out of that
    limit. Drive-letter paths are prefixed; UNC and already-extended paths
    pass through untouched. On other platforms the root is only made
    absolute.
    """
    absolute = root.resolve()
    if os.name == "nt" and not str(absolute).startswith("\\\\"):
        return Path(f"\\\\?\\{absolute}")
    return absolute


def _said(error: OSError) -> str:
    """What the system said about a file, and which file."""
    said = error.strerror or str(error)
    return f"{said}: {_readable(Path(error.filename))}" if error.filename else said


def _readable(path: Path) -> str:
    """The path as a person writes it, without the extended-length prefix of Windows."""
    return str(path).removeprefix("\\\\?\\")


def _fsync_directory(directory: Path) -> None:
    """Flush the directory entry so the rename itself is durable.

    POSIX only: Windows cannot open a directory for fsync, so there the
    rename's durability rides on the filesystem's own metadata journaling
    (NTFS); the object's bytes are fsynced on every platform above.
    """
    if os.name != "posix":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
