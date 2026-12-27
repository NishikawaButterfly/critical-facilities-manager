"""Evidence services: store uploads verified, attach them, serve them verified.

The attach is the auditable act. Every successful upload writes the bytes
to the content-addressed store first — fsynced before anything commits —
and then, in one transaction, the object row (created on first sight of
the content, reused on deduplication), the attachment row binding it to
its target, the declaration made in that request, and an audit entry on
the target carrying the SHA-256 and the same declaration.

The bytes are shared between sites and what was declared about them is not.
Whether the store already had them is something about other records, so
neither the attachment nor its entry says it. Downloads re-hash the stored bytes and
refuse to serve content that no longer matches. Nothing here updates or
deletes: evidence is append-only, like the audit trail it feeds.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import BinaryIO

from sqlalchemy import ColumnElement, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..domain import (
    COMMISSIONING_TRANSITIONS,
    ORDER_TRANSITIONS,
    PERMIT_TRANSITIONS,
    PUNCH_ITEM_TRANSITIONS,
    CommissioningTestStatus,
    DeclarationOrigin,
    MaintenanceOrderStatus,
    PunchItemStatus,
    WorkPermitStatus,
)
from ..errors import (
    ConflictError,
    EvidenceCorruptedError,
    NotFoundError,
    PayloadTooLargeError,
    RuleViolationError,
)
from ..evidence import EvidenceIntegrityError, EvidenceStore, StoredObject
from ..models import (
    CommissioningTest,
    EvidenceAttachment,
    EvidenceDeclaration,
    EvidenceObject,
    MaintenanceOrder,
    PunchItem,
    WorkPermit,
)
from .commissioning import ENTITY_TYPE as COMMISSIONING_ENTITY_TYPE
from .locks import lock_row
from .maintenance import ENTITY_TYPE as ORDER_ENTITY_TYPE
from .permits import ENTITY_TYPE as PERMIT_ENTITY_TYPE
from .punch_items import ENTITY_TYPE as PUNCH_ITEM_ENTITY_TYPE

AttachTarget = CommissioningTest | MaintenanceOrder | PunchItem | WorkPermit

UPLOAD_CHUNK_BYTES = 1024 * 1024
DEFAULT_CONTENT_TYPE = "application/octet-stream"
FILENAME_MAX_LENGTH = 255


def _attach_point(target: AttachTarget) -> tuple[str, str, bool]:
    """(audit entity type, attachment column, target is in a terminal state).

    Terminal is read from the domain transition tables, so the rule stays
    "evidence attaches while the record can still change" for every target
    — the same rule text evidence notes already follow on commissioning
    tests, where pending is the only non-terminal state.
    """
    if isinstance(target, CommissioningTest):
        terminal = not COMMISSIONING_TRANSITIONS[CommissioningTestStatus(target.status)]
        return COMMISSIONING_ENTITY_TYPE, "commissioning_test_id", terminal
    if isinstance(target, PunchItem):
        terminal = not PUNCH_ITEM_TRANSITIONS[PunchItemStatus(target.status)]
        return PUNCH_ITEM_ENTITY_TYPE, "punch_item_id", terminal
    if isinstance(target, MaintenanceOrder):
        terminal = not ORDER_TRANSITIONS[MaintenanceOrderStatus(target.status)]
        return ORDER_ENTITY_TYPE, "order_id", terminal
    terminal = not PERMIT_TRANSITIONS[WorkPermitStatus(target.status)]
    return PERMIT_ENTITY_TYPE, "permit_id", terminal


def safe_filename(declared: str | None) -> str:
    """The declared filename reduced to one safe path-less component.

    Directory parts are stripped, control characters and double quotes are
    removed (the name is echoed inside a Content-Disposition header), and
    the result is bounded. An upload without a usable name is rejected:
    the declared filename is part of what the audit trail records about
    the attach, so it cannot be empty.
    """
    candidate = (declared or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(
        character for character in candidate if character.isprintable() and character != '"'
    )
    cleaned = cleaned.strip().strip(".")[:FILENAME_MAX_LENGTH].strip()
    if not cleaned:
        raise RuleViolationError(
            "An evidence upload needs a usable declared filename.",
            error_code="evidence.filename_required",
        )
    return cleaned


def _capped_chunks(
    first: bytes, stream: BinaryIO, max_bytes: int, filename: str
) -> Iterator[bytes]:
    total = 0
    chunk = first
    while chunk:
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(
                f"Evidence file {filename!r} exceeds the upload limit of {max_bytes} bytes."
            )
        yield chunk
        chunk = stream.read(UPLOAD_CHUNK_BYTES)


def read_object_attachment(
    session: Session, object_id: str, readable: ColumnElement[bool]
) -> EvidenceAttachment:
    """The earliest attachment of the object that this request may read.

    An evidence object is readable through the domain objects it evidences:
    the same bytes may hang off several targets, and one attachment the
    caller's grants cover is enough. An object with no such attachment
    answers exactly what a missing one answers, so evidence cannot become a
    way around the scope of the record it belongs to. The attachment also
    says what the caller is shown of the object's origin.
    """
    attachment = session.scalars(
        select(EvidenceAttachment)
        .where(EvidenceAttachment.evidence_object_id == object_id, readable)
        .order_by(EvidenceAttachment.id)
        .limit(1)
    ).first()
    if attachment is None:
        raise NotFoundError(
            f"Evidence object {object_id} was not found.",
            error_code="evidence.not_found",
        )
    return attachment


def read_attachment(
    session: Session, attachment_id: int, readable: ColumnElement[bool]
) -> EvidenceAttachment:
    """The attachment with this number, if this request may read the record it is on.

    One on a record outside the caller's grants answers what a missing one does.
    """
    attachment = session.scalar(
        select(EvidenceAttachment).where(EvidenceAttachment.id == attachment_id, readable)
    )
    if attachment is None:
        raise NotFoundError(
            f"Evidence attachment {attachment_id} was not found.",
            error_code="evidence.attachment_not_found",
        )
    return attachment


def declaration_of(attachment: EvidenceAttachment) -> EvidenceDeclaration:
    """What was declared with this attachment. A row inserted by hand has nothing recorded."""
    return attachment.declaration or EvidenceDeclaration(origin=DeclarationOrigin.UNRECORDED)


def file_shown_as(attachment: EvidenceAttachment) -> tuple[str, str]:
    """The filename and the content type to serve the bytes of this attachment under.

    Where none was recorded the name is made from the hash. The object's row
    has a name too, but it may come from a site that the reader cannot read.
    """
    declaration = declaration_of(attachment)
    return (
        declaration.filename or f"evidence-{attachment.evidence_object.sha256[:12]}",
        declaration.content_type or DEFAULT_CONTENT_TYPE,
    )


def attachments_for(session: Session, target: AttachTarget) -> Sequence[EvidenceAttachment]:
    _, column, _ = _attach_point(target)
    return session.scalars(
        select(EvidenceAttachment)
        .where(getattr(EvidenceAttachment, column) == target.id)
        .order_by(EvidenceAttachment.id)
    ).all()


def _object_for(
    session: Session, stored: StoredObject, *, filename: str, content_type: str, actor: str
) -> EvidenceObject:
    """The row of these bytes, inserted if this is their first upload.

    Another first upload of the same bytes may be inserting it now. PostgreSQL
    waits for that one and then skips the insert, which updates nothing and so
    fires no append-only trigger. On SQLite the caller holds the write lock
    already, and there is no other.
    """
    known = select(EvidenceObject).where(EvidenceObject.sha256 == stored.sha256)
    evidence_object = session.scalar(known)
    if evidence_object is not None:
        return evidence_object
    values = {
        "sha256": stored.sha256,
        "size_bytes": stored.size_bytes,
        "filename": filename,
        "content_type": content_type,
        "uploaded_by": actor,
    }
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            postgresql.insert(EvidenceObject)
            .values(values)
            .on_conflict_do_nothing(index_elements=[EvidenceObject.sha256])
        )
        return session.scalars(known).one()
    evidence_object = EvidenceObject(**values)
    session.add(evidence_object)
    session.flush()
    return evidence_object


def _require_active(target: AttachTarget) -> None:
    entity_type, _, terminal = _attach_point(target)
    if terminal:
        raise ConflictError(
            f"Evidence can only be attached while the {entity_type.replace('_', ' ')} "
            f"is active; this one is {target.status!r}.",
            error_code="evidence.target_not_active",
        )


def store_and_attach(
    session: Session,
    store: EvidenceStore,
    actor: str,
    *,
    target: AttachTarget,
    stream: BinaryIO,
    declared_filename: str | None,
    declared_content_type: str | None,
    note: str | None,
    max_bytes: int,
) -> EvidenceAttachment:
    """Store one uploaded file and attach it to ``target``, audited.

    The content is hashed while it streams into the store, capped at
    ``max_bytes``, and durable (fsynced) before the transaction below
    commits — a committed attachment never references bytes that could
    still be lost. A crash after the store write leaves an orphaned
    object, which is harmless: content addressing makes the retry land on
    the same path. The declared filename and content type are client
    declarations, recorded as such; the hash and size are measured
    server-side and are what an audit can rely on.

    An upload can take long, so nothing is locked while the bytes arrive.
    The target is locked and checked again after them: it may have been
    closed, or given the same file, in the meantime.
    """
    _require_active(target)
    entity_type, column, _ = _attach_point(target)
    filename = safe_filename(declared_filename)
    content_type = (declared_content_type or "").strip()[:255] or DEFAULT_CONTENT_TYPE

    first = stream.read(UPLOAD_CHUNK_BYTES)
    if not first:
        raise RuleViolationError(
            "An evidence file needs content; the upload was empty.",
            error_code="evidence.empty",
        )
    try:
        stored = store.write(_capped_chunks(first, stream, max_bytes, filename))
    except OSError as error:
        raise store.unusable(error) from error

    lock_row(session, type(target), target.id, exclusive=True)
    _require_active(target)
    evidence_object = _object_for(
        session, stored, filename=filename, content_type=content_type, actor=actor
    )
    already_attached = session.scalar(
        select(EvidenceAttachment).where(
            EvidenceAttachment.evidence_object_id == evidence_object.id,
            getattr(EvidenceAttachment, column) == target.id,
        )
    )
    if already_attached is not None:
        raise ConflictError(
            f"Evidence object {evidence_object.id} (sha256 {stored.sha256}) is already "
            f"attached to this {entity_type.replace('_', ' ')}.",
            error_code="evidence.already_attached",
        )

    cleaned_note = note.strip() if note is not None else None
    attachment = EvidenceAttachment(
        evidence_object_id=evidence_object.id,
        note=cleaned_note or None,
        attached_by=actor,
    )
    setattr(attachment, column, target.id)
    session.add(attachment)
    session.flush()
    entry = record_audit(
        session,
        actor=actor,
        entity_type=entity_type,
        entity_id=target.id,
        action="evidence_attached",
        site_id=target.site_id,
        before=None,
        after={
            "attachment_id": attachment.id,
            "evidence_object_id": evidence_object.id,
            "sha256": stored.sha256,
            "size_bytes": stored.size_bytes,
            "filename": filename,
            "content_type": content_type,
            "note": cleaned_note or None,
        },
    )
    session.flush()
    session.add(
        EvidenceDeclaration(
            attachment_id=attachment.id,
            filename=filename,
            content_type=content_type,
            origin=DeclarationOrigin.ATTACH,
            source_audit_entry_id=entry.id,
        )
    )
    session.commit()
    return attachment


def verified_content(store: EvidenceStore, evidence_object: EvidenceObject) -> bytes:
    """The stored bytes, re-hashed against the recorded SHA-256 first.

    A mismatch — bit rot, tampering, a missing file — surfaces as a clear
    500 instead of silently wrong evidence with a success status.
    """
    try:
        return store.read_verified(evidence_object.sha256)
    except EvidenceIntegrityError as exc:
        raise EvidenceCorruptedError(
            f"Evidence object {evidence_object.id} cannot be served: {exc}"
        ) from exc
