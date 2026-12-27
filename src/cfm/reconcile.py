"""Compare what the database records about stored files with the evidence directory.

The two are backed up and restored separately, so one can be older than the
other. This only reads: it changes neither, and works while the application runs.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import batched

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .evidence import EvidenceIntegrityError, EvidenceStore, FoundFile
from .models import EvidenceAttachment, EvidenceObject

BATCH = 500
UNDER_WAY_SECONDS = 60
"""A temporary file written this recently belongs to an upload or a check under way."""

RECORDS = (
    ("commissioning test", EvidenceAttachment.commissioning_test_id),
    ("punch item", EvidenceAttachment.punch_item_id),
    ("maintenance order", EvidenceAttachment.order_id),
    ("work permit", EvidenceAttachment.permit_id),
)


@dataclass(frozen=True)
class Loss:
    """A recorded file that the directory cannot give back as it was."""

    kind: str
    """``missing``, ``damaged`` or ``unreadable``."""
    sha256: str
    reason: str | None = None
    records: tuple[str, ...] = ()
    """What the file is evidence of, as ``punch item <id>``."""


@dataclass(frozen=True)
class Reconciliation:
    """What a comparison found."""

    recorded: int
    losses: Sequence[Loss] = ()
    unrecorded: Sequence[FoundFile] = ()
    """Files at the place of their hash that no row names. They do no harm."""
    unexpected: Sequence[FoundFile] = ()
    """Files that a finished upload does not leave: a part of a broken one, or a file of others."""


def reconcile(
    session_factory: sessionmaker[Session], store: EvidenceStore, *, read: bool = False
) -> Reconciliation:
    """Compare the two halves, and with ``read`` also hash the content of each file.

    The rows come first. A file is stored before its row, so an upload that is
    under way can only add a file without a row, and never a row without a file.
    No transaction stays open while the files are read, because on SQLite it
    would keep the application from writing.
    """
    with session_factory() as session:
        rows = session.execute(
            select(EvidenceObject.sha256, EvidenceObject.size_bytes).order_by(
                EvidenceObject.created_at, EvidenceObject.id
            )
        ).all()
    losses = [
        loss
        for sha256, size_bytes in rows
        if (loss := _loss(store, sha256, size_bytes, read=read)) is not None
    ]
    recorded = {sha256 for sha256, _ in rows}
    listed_at = time.time()
    others = [
        found
        for found in store.files()
        if found.sha256 not in recorded and not _under_way(found, listed_at)
    ]
    with session_factory() as session:
        records = _records_of(session, [loss.sha256 for loss in losses])
        # Rows of the uploads that ended in the meantime.
        since = _recorded(session, [found.sha256 for found in others if found.sha256])
    return Reconciliation(
        recorded=len(rows),
        losses=[replace(loss, records=tuple(records.get(loss.sha256, ()))) for loss in losses],
        unrecorded=[found for found in others if found.sha256 and found.sha256 not in since],
        unexpected=[found for found in others if found.sha256 is None],
    )


def _under_way(found: FoundFile, now: float) -> bool:
    return found.temporary and now - found.modified < UNDER_WAY_SECONDS


def _loss(store: EvidenceStore, sha256: str, size_bytes: int, *, read: bool) -> Loss | None:
    try:
        size = store.size_of(sha256)
        if size is None:
            return Loss("missing", sha256)
        if size != size_bytes:
            return Loss("damaged", sha256, f"{size} bytes in place of {size_bytes}")
        if read:
            store.read_verified(sha256)
    except EvidenceIntegrityError:
        return Loss("damaged", sha256, "other content")
    except OSError as error:
        return Loss("unreadable", sha256, error.strerror or str(error))
    return None


def _records_of(session: Session, hashes: Sequence[str]) -> dict[str, list[str]]:
    """What each of these files is attached to, in the order of the attachments."""
    records: dict[str, list[str]] = {}
    columns = [column for _, column in RECORDS]
    for some in _batches(hashes):
        attachments = session.execute(
            select(EvidenceObject.sha256, *columns)
            .join(EvidenceAttachment, EvidenceAttachment.evidence_object_id == EvidenceObject.id)
            .where(EvidenceObject.sha256.in_(some))
            .order_by(EvidenceAttachment.id)
        )
        for sha256, *targets in attachments:
            records.setdefault(sha256, []).extend(
                f"{name} {target}"
                for (name, _), target in zip(RECORDS, targets, strict=True)
                if target is not None
            )
    return records


def _recorded(session: Session, hashes: Sequence[str]) -> set[str]:
    return {
        sha256
        for some in _batches(hashes)
        for sha256 in session.scalars(
            select(EvidenceObject.sha256).where(EvidenceObject.sha256.in_(some))
        )
    }


def _batches(hashes: Iterable[str]) -> Iterator[tuple[str, ...]]:
    """A database takes only so many parameters in one statement."""
    return batched(hashes, BATCH)
