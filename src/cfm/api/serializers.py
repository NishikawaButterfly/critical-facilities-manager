"""ORM-to-response conversion helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from ..audit_view import view_of
from ..domain import (
    AssetCriticality,
    AssetStatus,
    CommissioningTestStatus,
    ConstraintKind,
    ConstraintStatus,
    DeclarationOrigin,
    IncidentSeverity,
    IncidentStatus,
    LocationKind,
    MaintenanceOrderStatus,
    MaintenanceOrderType,
    ProcedureKind,
    ProcedureStatus,
    PunchItemCategory,
    PunchItemSeverity,
    PunchItemStatus,
    UserRole,
    WorkPermitStatus,
)
from ..models import (
    ApiToken,
    Asset,
    AuditEntry,
    CommissioningEvidence,
    CommissioningTest,
    Constraint,
    EvidenceAttachment,
    Incident,
    Location,
    MaintenanceOrder,
    Procedure,
    PunchItem,
    SiteGrant,
    User,
    WorkPermit,
)
from ..schemas import (
    ApiTokenCreatedResponse,
    ApiTokenResponse,
    AssetResponse,
    AuditEntryResponse,
    CommissioningEvidenceResponse,
    CommissioningTestResponse,
    ConstraintResponse,
    EvidenceAttachmentResponse,
    EvidenceObjectResponse,
    IncidentResponse,
    LocationResponse,
    MaintenanceOrderResponse,
    ProcedureResponse,
    PunchItemResponse,
    SiteGrantResponse,
    UserResponse,
    WorkPermitResponse,
)
from ..scopes import scope_label
from ..services.evidence import declaration_of, file_shown_as


def ensure_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; make every timestamp explicitly UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def user_response(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=UserRole(user.role),
        is_active=user.is_active,
        created_at=ensure_utc(user.created_at),
        updated_at=ensure_utc(user.updated_at),
    )


def api_token_response(token: ApiToken) -> ApiTokenResponse:
    return ApiTokenResponse(
        id=token.id,
        label=token.label,
        expires_at=ensure_utc(token.expires_at) if token.expires_at is not None else None,
        revoked=token.revoked,
        created_at=ensure_utc(token.created_at),
    )


def api_token_created_response(token: ApiToken, secret: str) -> ApiTokenCreatedResponse:
    """The only serializer that ever sees a token secret, used exactly once."""
    return ApiTokenCreatedResponse(
        id=token.id,
        label=token.label,
        expires_at=ensure_utc(token.expires_at) if token.expires_at is not None else None,
        revoked=token.revoked,
        created_at=ensure_utc(token.created_at),
        token=secret,
    )


def site_grant_response(grant: SiteGrant) -> SiteGrantResponse:
    return SiteGrantResponse(
        id=grant.id,
        user_id=grant.user_id,
        site_id=grant.site_id,
        scope=scope_label(grant.site_id),
        created_at=ensure_utc(grant.created_at),
    )


def location_response(location: Location) -> LocationResponse:
    return LocationResponse(
        id=location.id,
        kind=LocationKind(location.kind),
        code=location.code,
        name=location.name,
        parent_id=location.parent_id,
        created_at=ensure_utc(location.created_at),
        updated_at=ensure_utc(location.updated_at),
    )


def asset_response(asset: Asset) -> AssetResponse:
    return AssetResponse(
        id=asset.id,
        tag=asset.tag,
        name=asset.name,
        asset_type=asset.asset_type,
        criticality=AssetCriticality(asset.criticality),
        status=AssetStatus(asset.status),
        location_id=asset.location_id,
        site_id=asset.site_id,
        created_at=ensure_utc(asset.created_at),
        updated_at=ensure_utc(asset.updated_at),
    )


def order_response(order: MaintenanceOrder) -> MaintenanceOrderResponse:
    return MaintenanceOrderResponse(
        id=order.id,
        order_type=MaintenanceOrderType(order.order_type),
        status=MaintenanceOrderStatus(order.status),
        asset_id=order.asset_id,
        site_id=order.site_id,
        title=order.title,
        description=order.description,
        due_date=order.due_date,
        completion_notes=order.completion_notes,
        created_at=ensure_utc(order.created_at),
        updated_at=ensure_utc(order.updated_at),
    )


def procedure_response(procedure: Procedure) -> ProcedureResponse:
    return ProcedureResponse(
        id=procedure.id,
        kind=ProcedureKind(procedure.kind),
        status=ProcedureStatus(procedure.status),
        title=procedure.title,
        steps=list(procedure.steps),
        version=procedure.version,
        predecessor_id=procedure.predecessor_id,
        last_edited_by=procedure.last_edited_by,
        approved_by=procedure.approved_by,
        created_at=ensure_utc(procedure.created_at),
        updated_at=ensure_utc(procedure.updated_at),
    )


def work_permit_response(permit: WorkPermit) -> WorkPermitResponse:
    return WorkPermitResponse(
        id=permit.id,
        order_id=permit.order_id,
        site_id=permit.site_id,
        procedure_id=permit.procedure_id,
        scope=permit.scope,
        status=WorkPermitStatus(permit.status),
        requested_by=permit.requested_by,
        issued_by=permit.issued_by,
        completion_note=permit.completion_note,
        created_at=ensure_utc(permit.created_at),
        updated_at=ensure_utc(permit.updated_at),
    )


def incident_response(incident: Incident) -> IncidentResponse:
    return IncidentResponse(
        id=incident.id,
        asset_id=incident.asset_id,
        site_id=incident.site_id,
        severity=IncidentSeverity(incident.severity),
        status=IncidentStatus(incident.status),
        title=incident.title,
        description=incident.description,
        resolution_notes=incident.resolution_notes,
        corrective_order_id=incident.corrective_order_id,
        created_at=ensure_utc(incident.created_at),
        updated_at=ensure_utc(incident.updated_at),
    )


def punch_item_response(item: PunchItem) -> PunchItemResponse:
    return PunchItemResponse(
        id=item.id,
        asset_id=item.asset_id,
        location_id=item.location_id,
        site_id=item.site_id,
        category=PunchItemCategory(item.category),
        severity=PunchItemSeverity(item.severity),
        status=PunchItemStatus(item.status),
        title=item.title,
        description=item.description,
        due_date=item.due_date,
        started_by=item.started_by,
        verified_by=item.verified_by,
        closing_note=item.closing_note,
        created_at=ensure_utc(item.created_at),
        updated_at=ensure_utc(item.updated_at),
    )


def commissioning_evidence_response(entry: CommissioningEvidence) -> CommissioningEvidenceResponse:
    return CommissioningEvidenceResponse(
        id=entry.id,
        note=entry.note,
        actor=entry.actor,
        recorded_at=ensure_utc(entry.recorded_at),
    )


def commissioning_test_response(test: CommissioningTest) -> CommissioningTestResponse:
    return CommissioningTestResponse(
        id=test.id,
        asset_id=test.asset_id,
        site_id=test.site_id,
        procedure_id=test.procedure_id,
        title=test.title,
        planned_date=test.planned_date,
        status=CommissioningTestStatus(test.status),
        executed_by=test.executed_by,
        witnessed_by=test.witnessed_by,
        punch_item_id=test.punch_item_id,
        evidence=[commissioning_evidence_response(entry) for entry in test.evidence],
        created_at=ensure_utc(test.created_at),
        updated_at=ensure_utc(test.updated_at),
    )


def evidence_object_response(attachment: EvidenceAttachment) -> EvidenceObjectResponse:
    """The object as one of its attachments shows it.

    The object's own row names whoever stored the bytes first, on whichever
    site that was, so nothing but the hash and the size is taken from it.
    """
    evidence_object = attachment.evidence_object
    filename, content_type = file_shown_as(attachment)
    return EvidenceObjectResponse(
        id=evidence_object.id,
        sha256=evidence_object.sha256,
        size_bytes=evidence_object.size_bytes,
        filename=filename,
        content_type=content_type,
        uploaded_by=attachment.attached_by,
        created_at=ensure_utc(attachment.attached_at),
    )


def evidence_attachment_response(attachment: EvidenceAttachment) -> EvidenceAttachmentResponse:
    declaration = declaration_of(attachment)
    return EvidenceAttachmentResponse(
        id=attachment.id,
        evidence_object=evidence_object_response(attachment),
        filename=declaration.filename,
        content_type=declaration.content_type,
        declaration_origin=DeclarationOrigin(declaration.origin),
        commissioning_test_id=attachment.commissioning_test_id,
        punch_item_id=attachment.punch_item_id,
        order_id=attachment.order_id,
        permit_id=attachment.permit_id,
        note=attachment.note,
        attached_by=attachment.attached_by,
        attached_at=ensure_utc(attachment.attached_at),
    )


def constraint_response(constraint: Constraint, asset_ids: Sequence[str]) -> ConstraintResponse:
    """A constraint with the membership the caller is allowed to see.

    The member assets are site-owned even though the constraint itself is
    not, so the caller passes the ids their grants cover rather than the
    relationship's full list.
    """
    return ConstraintResponse(
        id=constraint.id,
        kind=ConstraintKind(constraint.kind),
        name=constraint.name,
        description=constraint.description,
        status=ConstraintStatus(constraint.status),
        asset_ids=list(asset_ids),
        created_at=ensure_utc(constraint.created_at),
        updated_at=ensure_utc(constraint.updated_at),
    )


def audit_entry_response(entry: AuditEntry, sites: Sequence[str] | None) -> AuditEntryResponse:
    """The entry as a reader of these sites sees it, or of all of them for ``None``."""
    view = view_of(entry, sites)
    return AuditEntryResponse(
        id=entry.id,
        occurred_at=ensure_utc(entry.occurred_at),
        actor=entry.actor,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        action=entry.action,
        scope=view.scope,
        resource_scope=entry.resource_scope,
        before=view.before,
        after=view.after,
        withheld=view.withheld,
    )
