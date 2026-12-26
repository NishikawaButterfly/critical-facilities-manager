"""Evidence file endpoints: upload-and-attach, list, metadata, download.

Uploading is always an attach: the file arrives as multipart form data on
the domain object it evidences, the site-scope check guards it exactly
like any other write on that target, and the audit entry carries the
content hash. Reads follow the scope of that target too, all the way
down: a listing answers only for a record the caller may read, an attachment
follows its record, and object metadata and content answer only while at least
one of the object's attachments hangs off a record the caller may read — so
evidence is not a side door into another site's work. What was declared about
a file comes from an attachment the caller may read as well, never from the
first upload of the same bytes. The bytes are re-verified against the
recorded hash before they are served, always with an attachment
disposition and ``nosniff`` because the content type is a client
declaration. There is no delete endpoint anywhere below: evidence is
append-only, like the audit trail it feeds.
"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Path, Response, UploadFile
from sqlalchemy.orm import Session

from ..config import Settings
from ..evidence import EvidenceStore
from ..models import (
    CommissioningTest,
    EvidenceAttachment,
    MaintenanceOrder,
    PunchItem,
    WorkPermit,
)
from ..schemas import EvidenceAttachmentResponse, EvidenceObjectResponse
from ..services.commissioning import read_test
from ..services.evidence import (
    AttachTarget,
    attachments_for,
    file_shown_as,
    read_attachment,
    read_object_attachment,
    store_and_attach,
    verified_content,
)
from ..services.maintenance import read_order
from ..services.permits import read_permit
from ..services.punch_items import read_punch_item
from .deps import (
    ActorDep,
    EvidenceStoreDep,
    SessionDep,
    SettingsDep,
    SiteAccessDep,
)
from .serializers import evidence_attachment_response, evidence_object_response

router = APIRouter(tags=["evidence"])

UploadDep = Annotated[UploadFile, File(description="The evidence file to store and attach.")]
NoteDep = Annotated[
    str | None,
    Form(description="Optional note recording why this file evidences the target."),
]
AttachmentId = Annotated[
    int, Path(ge=1, le=2**31 - 1, description="The number of the attachment, as listed.")
]
"""Bounded by the column, so that no number makes the database fail."""


def _attach(
    session: Session,
    *,
    actor: str,
    store: EvidenceStore,
    settings: Settings,
    target: AttachTarget,
    file: UploadFile,
    note: str | None,
) -> EvidenceAttachmentResponse:
    attachment = store_and_attach(
        session,
        store,
        actor,
        target=target,
        stream=file.file,
        declared_filename=file.filename,
        declared_content_type=file.content_type,
        note=note,
        max_bytes=settings.evidence_max_mb * 1024 * 1024,
    )
    return evidence_attachment_response(attachment)


@router.post(
    "/commissioning-tests/{test_id}/evidence-files",
    response_model=EvidenceAttachmentResponse,
    status_code=201,
)
def attach_to_commissioning_test(
    test_id: str,
    *,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
    store: EvidenceStoreDep,
    settings: SettingsDep,
    file: UploadDep,
    note: NoteDep = None,
) -> EvidenceAttachmentResponse:
    test = read_test(session, test_id, access.readable(CommissioningTest))
    access.require_site(test.site_id)
    return _attach(
        session, actor=actor, store=store, settings=settings, target=test, file=file, note=note
    )


@router.get(
    "/commissioning-tests/{test_id}/evidence-files",
    response_model=list[EvidenceAttachmentResponse],
)
def list_commissioning_test_evidence(
    test_id: str, session: SessionDep, access: SiteAccessDep
) -> list[EvidenceAttachmentResponse]:
    test = read_test(session, test_id, access.readable(CommissioningTest))
    return [evidence_attachment_response(item) for item in attachments_for(session, test)]


@router.post(
    "/punch-items/{punch_item_id}/evidence-files",
    response_model=EvidenceAttachmentResponse,
    status_code=201,
)
def attach_to_punch_item(
    punch_item_id: str,
    *,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
    store: EvidenceStoreDep,
    settings: SettingsDep,
    file: UploadDep,
    note: NoteDep = None,
) -> EvidenceAttachmentResponse:
    item = read_punch_item(session, punch_item_id, access.readable(PunchItem))
    access.require_site(item.site_id)
    return _attach(
        session, actor=actor, store=store, settings=settings, target=item, file=file, note=note
    )


@router.get(
    "/punch-items/{punch_item_id}/evidence-files",
    response_model=list[EvidenceAttachmentResponse],
)
def list_punch_item_evidence(
    punch_item_id: str, session: SessionDep, access: SiteAccessDep
) -> list[EvidenceAttachmentResponse]:
    item = read_punch_item(session, punch_item_id, access.readable(PunchItem))
    return [evidence_attachment_response(entry) for entry in attachments_for(session, item)]


@router.post(
    "/maintenance-orders/{order_id}/evidence-files",
    response_model=EvidenceAttachmentResponse,
    status_code=201,
)
def attach_to_order(
    order_id: str,
    *,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
    store: EvidenceStoreDep,
    settings: SettingsDep,
    file: UploadDep,
    note: NoteDep = None,
) -> EvidenceAttachmentResponse:
    order = read_order(session, order_id, access.readable(MaintenanceOrder))
    access.require_site(order.site_id)
    return _attach(
        session, actor=actor, store=store, settings=settings, target=order, file=file, note=note
    )


@router.get(
    "/maintenance-orders/{order_id}/evidence-files",
    response_model=list[EvidenceAttachmentResponse],
)
def list_order_evidence(
    order_id: str, session: SessionDep, access: SiteAccessDep
) -> list[EvidenceAttachmentResponse]:
    order = read_order(session, order_id, access.readable(MaintenanceOrder))
    return [evidence_attachment_response(entry) for entry in attachments_for(session, order)]


@router.post(
    "/work-permits/{permit_id}/evidence-files",
    response_model=EvidenceAttachmentResponse,
    status_code=201,
)
def attach_to_permit(
    permit_id: str,
    *,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
    store: EvidenceStoreDep,
    settings: SettingsDep,
    file: UploadDep,
    note: NoteDep = None,
) -> EvidenceAttachmentResponse:
    permit = read_permit(session, permit_id, access.readable(WorkPermit))
    access.require_site(permit.site_id)
    return _attach(
        session, actor=actor, store=store, settings=settings, target=permit, file=file, note=note
    )


@router.get(
    "/work-permits/{permit_id}/evidence-files",
    response_model=list[EvidenceAttachmentResponse],
)
def list_permit_evidence(
    permit_id: str, session: SessionDep, access: SiteAccessDep
) -> list[EvidenceAttachmentResponse]:
    permit = read_permit(session, permit_id, access.readable(WorkPermit))
    return [evidence_attachment_response(entry) for entry in attachments_for(session, permit)]


@router.get("/evidence-attachments/{attachment_id}", response_model=EvidenceAttachmentResponse)
def get_evidence_attachment_endpoint(
    attachment_id: AttachmentId, session: SessionDep, access: SiteAccessDep
) -> EvidenceAttachmentResponse:
    return evidence_attachment_response(
        read_attachment(session, attachment_id, access.readable(EvidenceAttachment))
    )


@router.get("/evidence-objects/{object_id}", response_model=EvidenceObjectResponse)
def get_evidence_object_endpoint(
    object_id: str, session: SessionDep, access: SiteAccessDep
) -> EvidenceObjectResponse:
    """The object, with the declaration of its earliest attachment the caller may read."""
    return evidence_object_response(
        read_object_attachment(session, object_id, access.readable(EvidenceAttachment))
    )


def _content_disposition(filename: str) -> str:
    """An attachment disposition safe for the latin-1 header encoding.

    The plain ``filename`` carries an ASCII-only fallback; the RFC 5987
    ``filename*`` parameter carries the declared name percent-encoded, so
    non-ASCII filenames survive without breaking header encoding.
    """
    fallback = "".join(
        character if character.isascii() and character not in '";\\' else "_"
        for character in filename
    )
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback or 'evidence'}\"; filename*=UTF-8''{encoded}"


def _download(store: EvidenceStore, attachment: EvidenceAttachment) -> Response:
    """The stored bytes under what this attachment declares, re-verified first.

    A corrupted or missing object answers 500 instead of serving silently
    wrong bytes. Content is always served as an attachment with
    ``nosniff`` because the content type is a client declaration.
    """
    filename, content_type = file_shown_as(attachment)
    return Response(
        content=verified_content(store, attachment.evidence_object),
        media_type=content_type,
        headers={
            "Content-Disposition": _content_disposition(filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/evidence-attachments/{attachment_id}/content", response_class=Response)
def download_evidence_attachment(
    attachment_id: AttachmentId,
    session: SessionDep,
    access: SiteAccessDep,
    store: EvidenceStoreDep,
) -> Response:
    """The stored bytes, re-verified, under the name declared with this attachment."""
    return _download(
        store, read_attachment(session, attachment_id, access.readable(EvidenceAttachment))
    )


@router.get("/evidence-objects/{object_id}/content", response_class=Response)
def download_evidence_object(
    object_id: str, session: SessionDep, access: SiteAccessDep, store: EvidenceStoreDep
) -> Response:
    """The stored bytes, re-verified, under the name that the object's metadata shows."""
    return _download(
        store, read_object_attachment(session, object_id, access.readable(EvidenceAttachment))
    )
