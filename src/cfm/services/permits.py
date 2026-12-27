"""Work permit services."""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..domain import (
    PERMIT_TRANSITIONS,
    MaintenanceOrderStatus,
    ProcedureStatus,
    WorkPermitStatus,
)
from ..errors import ConflictError, NotFoundError, RuleViolationError
from ..models import MaintenanceOrder, Procedure, WorkPermit
from .locks import lock_row

ENTITY_TYPE = "work_permit"

PERMITTABLE_ORDER_STATUSES = frozenset(
    {MaintenanceOrderStatus.SCHEDULED, MaintenanceOrderStatus.IN_PROGRESS}
)

_ENDS_THE_REQUEST = frozenset({WorkPermitStatus.WITHDRAWN, WorkPermitStatus.DECLINED})


def permit_snapshot(permit: WorkPermit) -> dict[str, Any]:
    return {
        "id": permit.id,
        "order_id": permit.order_id,
        "procedure_id": permit.procedure_id,
        "scope": permit.scope,
        "status": permit.status,
        "requested_by": permit.requested_by,
        "issued_by": permit.issued_by,
        "completion_note": permit.completion_note,
    }


def _not_found(permit_id: str) -> NotFoundError:
    return NotFoundError(
        f"Work permit {permit_id} was not found.",
        error_code="work_permit.not_found",
    )


def read_permit(session: Session, permit_id: str, readable: ColumnElement[bool]) -> WorkPermit:
    """The permit addressed by ``permit_id``, if this request may read it.

    A permit on a site the caller holds no grant for answers exactly what a
    missing one answers.
    """
    permit = session.scalar(select(WorkPermit).where(WorkPermit.id == permit_id, readable))
    if permit is None:
        raise _not_found(permit_id)
    return permit


def create_permit(
    session: Session,
    actor: str,
    *,
    order: MaintenanceOrder,
    procedure_id: str | None,
    scope: str,
) -> WorkPermit:
    if MaintenanceOrderStatus(order.status) not in PERMITTABLE_ORDER_STATUSES:
        raise RuleViolationError(
            f"A work permit requires a scheduled or in_progress maintenance order; "
            f"order {order.id} is {order.status!r}.",
            error_code="work_permit.order_not_active",
        )
    if procedure_id is not None:
        procedure = lock_row(session, Procedure, procedure_id, exclusive=False)
        if procedure is None:
            raise RuleViolationError(
                f"Procedure {procedure_id} was not found.",
                error_code="work_permit.procedure_not_found",
            )
        if ProcedureStatus(procedure.status) is not ProcedureStatus.APPROVED:
            raise RuleViolationError(
                f"A work permit can only reference an approved procedure; "
                f"procedure {procedure_id} is {procedure.status!r}.",
                error_code="work_permit.procedure_not_approved",
            )
    permit = WorkPermit(
        order_id=order.id,
        site_id=order.site_id,
        procedure_id=procedure_id,
        scope=scope,
        status=WorkPermitStatus.REQUESTED.value,
        requested_by=actor,
        issued_by=None,
        completion_note=None,
    )
    session.add(permit)
    session.flush()
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=permit.id,
        action="created",
        site_id=permit.site_id,
        before=None,
        after=permit_snapshot(permit),
    )
    session.commit()
    return permit


def _no_longer_in_force(session: Session, permit: WorkPermit) -> ConflictError | None:
    """Why the permit cannot be issued: its order is over or its procedure is withdrawn.

    Both held when the permit was requested. The locks keep them as they are
    until the permit is issued.
    """
    active = MaintenanceOrder.status.in_(status.value for status in PERMITTABLE_ORDER_STATUSES)
    if lock_row(session, MaintenanceOrder, permit.order_id, active, exclusive=False) is None:
        return ConflictError(
            "A work permit can only be issued while its maintenance order is scheduled or "
            f"in_progress; order {permit.order_id} no longer is.",
            error_code="work_permit.order_no_longer_active",
        )
    if permit.procedure_id is None:
        return None
    approved = Procedure.status == ProcedureStatus.APPROVED.value
    if lock_row(session, Procedure, permit.procedure_id, approved, exclusive=False) is None:
        return ConflictError(
            "A work permit can only be issued while its procedure is approved; "
            f"procedure {permit.procedure_id} no longer is.",
            error_code="work_permit.procedure_no_longer_approved",
        )
    return None


def _check_actor(actor: str, permit: WorkPermit, to_status: WorkPermitStatus) -> None:
    """A second person answers a request. Only the first takes it back."""
    if to_status is WorkPermitStatus.WITHDRAWN and actor != permit.requested_by:
        raise ConflictError(
            f"A work permit can only be withdrawn by its requester ({permit.requested_by!r}); "
            "anyone else can decline it.",
            error_code="work_permit.withdrawer_must_be_requester",
        )
    if to_status is WorkPermitStatus.DECLINED and actor == permit.requested_by:
        raise ConflictError(
            f"A work permit must be declined by someone other than its requester "
            f"({permit.requested_by!r}), who can withdraw it.",
            error_code="work_permit.decliner_must_differ",
        )
    if to_status is WorkPermitStatus.ISSUED and actor == permit.requested_by:
        raise ConflictError(
            f"A work permit must be issued by someone other than its requester "
            f"({permit.requested_by!r}).",
            error_code="work_permit.issuer_must_differ",
        )


def transition_permit(
    session: Session,
    actor: str,
    permit: WorkPermit,
    to_status: WorkPermitStatus,
    *,
    note: str | None = None,
) -> WorkPermit:
    issuing = to_status is WorkPermitStatus.ISSUED
    # The order and the procedure are locked before the permit, and judged after it.
    not_in_force = _no_longer_in_force(session, permit) if issuing else None
    lock_row(session, WorkPermit, permit.id, exclusive=True)
    current = WorkPermitStatus(permit.status)
    allowed = PERMIT_TRANSITIONS[current]
    if to_status not in allowed:
        allowed_names = ", ".join(sorted(status.value for status in allowed)) or "none"
        raise ConflictError(
            f"Work permit status cannot change from {current.value!r} to {to_status.value!r}; "
            f"allowed: {allowed_names}.",
            error_code="work_permit.invalid_transition",
        )
    cleaned_note = note.strip() if note is not None else None
    if to_status is WorkPermitStatus.CLOSED and not cleaned_note:
        raise RuleViolationError(
            "A completion note is required to close a work permit.",
            error_code="work_permit.completion_note_required",
        )
    if to_status in _ENDS_THE_REQUEST and not cleaned_note:
        raise RuleViolationError(
            "A reason is required to withdraw or decline a work permit.",
            error_code="work_permit.reason_required",
        )
    _check_actor(actor, permit, to_status)
    if not_in_force is not None:
        raise not_in_force
    before: dict[str, Any] = {"status": current.value}
    after: dict[str, Any] = {"status": to_status.value}
    if issuing:
        before["issued_by"] = permit.issued_by
        after["issued_by"] = actor
        permit.issued_by = actor
    if cleaned_note:
        before["completion_note"] = permit.completion_note
        after["completion_note"] = cleaned_note
        permit.completion_note = cleaned_note
    permit.status = to_status.value
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=permit.id,
        action="status_changed",
        site_id=permit.site_id,
        before=before,
        after=after,
    )
    session.commit()
    return permit
