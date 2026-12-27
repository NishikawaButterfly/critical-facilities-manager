"""Maintenance order services."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session, aliased

from ..audit import jsonable, record_audit
from ..domain import (
    ORDER_TRANSITIONS,
    AssetCriticality,
    ConstraintKind,
    ConstraintStatus,
    MaintenanceOrderStatus,
    MaintenanceOrderType,
    WorkPermitStatus,
)
from ..errors import ConflictError, NotFoundError, RuleViolationError
from ..models import Asset, Constraint, ConstraintMember, MaintenanceOrder, WorkPermit
from .locks import lock_row, lock_rows

ENTITY_TYPE = "maintenance_order"

EDITABLE_STATUSES = frozenset({MaintenanceOrderStatus.DRAFT, MaintenanceOrderStatus.SCHEDULED})

_ENDING_THE_ORDER = {
    MaintenanceOrderStatus.DONE: "completing",
    MaintenanceOrderStatus.CANCELLED: "cancelling",
}


def order_snapshot(order: MaintenanceOrder) -> dict[str, Any]:
    return {
        "id": order.id,
        "order_type": order.order_type,
        "status": order.status,
        "asset_id": order.asset_id,
        "title": order.title,
        "description": order.description,
        "due_date": order.due_date.isoformat(),
        "completion_notes": order.completion_notes,
    }


def _not_found(order_id: str) -> NotFoundError:
    return NotFoundError(
        f"Maintenance order {order_id} was not found.",
        error_code="maintenance_order.not_found",
    )


def read_order(session: Session, order_id: str, readable: ColumnElement[bool]) -> MaintenanceOrder:
    """The order addressed by ``order_id``, if this request may read it.

    An order on a site the caller holds no grant for answers exactly what a
    missing one answers.
    """
    order = session.scalar(
        select(MaintenanceOrder).where(MaintenanceOrder.id == order_id, readable)
    )
    if order is None:
        raise _not_found(order_id)
    return order


def create_order(
    session: Session,
    actor: str,
    *,
    order_type: MaintenanceOrderType,
    asset: Asset,
    title: str,
    description: str | None,
    due_date: date,
) -> MaintenanceOrder:
    order = MaintenanceOrder(
        order_type=order_type.value,
        status=MaintenanceOrderStatus.DRAFT.value,
        asset_id=asset.id,
        site_id=asset.site_id,
        title=title,
        description=description,
        due_date=due_date,
    )
    session.add(order)
    session.flush()
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=order.id,
        action="created",
        site_id=order.site_id,
        before=None,
        after=order_snapshot(order),
    )
    session.commit()
    return order


def update_order(
    session: Session,
    actor: str,
    order: MaintenanceOrder,
    updates: dict[str, Any],
) -> MaintenanceOrder:
    lock_row(session, MaintenanceOrder, order.id, exclusive=True)
    if MaintenanceOrderStatus(order.status) not in EDITABLE_STATUSES:
        raise ConflictError(
            f"A maintenance order can only be edited while draft or scheduled; "
            f"this one is {order.status!r}.",
            error_code="maintenance_order.not_editable",
        )
    applied: dict[str, Any] = {}
    changes_before: dict[str, Any] = {}
    changes_after: dict[str, Any] = {}
    for field_name in ("title", "description", "due_date"):
        if field_name not in updates:
            continue
        old_value = getattr(order, field_name)
        new_value = updates[field_name]
        if old_value != new_value:
            applied[field_name] = new_value
            changes_before[field_name] = jsonable(old_value)
            changes_after[field_name] = jsonable(new_value)
    if not applied:
        return order
    for field_name, new_value in applied.items():
        setattr(order, field_name, new_value)
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=order.id,
        action="updated",
        site_id=order.site_id,
        before=changes_before,
        after=changes_after,
    )
    session.commit()
    return order


def _readable_conflict(
    session: Session, conflicting_order: MaintenanceOrder, readable: ColumnElement[bool]
) -> bool:
    """Whether this request could have fetched the blocking order directly.

    The same filter :func:`read_order` applies, asked about one row that is
    already in hand: if it admits the row, the caller may be told everything
    about it, because a plain ``GET`` would have told them anyway.
    """
    admitted = session.scalar(
        select(MaintenanceOrder.id).where(MaintenanceOrder.id == conflicting_order.id, readable)
    )
    return admitted is not None


def _check_mutual_exclusion(
    session: Session, order: MaintenanceOrder, readable: ColumnElement[bool]
) -> None:
    """Reject starting the order while a sibling constrained asset is under work.

    This guard sits next to the open-permit guard below: it looks for an
    active ``mutual_exclusive_maintenance`` constraint that contains the
    order's asset and another member asset with an order already in
    progress, and names the constraint that fired.

    How much it says about the conflicting order depends on ``readable``,
    the caller's read filter for maintenance orders. A refusal must not
    hand over what a read withholds: when the blocking order sits outside
    the caller's grants — where a direct fetch answers 404 — its id, its
    title and its asset are left out, and the message says only that a
    member asset the caller cannot see is under maintenance. The constraint
    itself stays readable, because it binds the asset of the caller's own
    order, so its name and id stay in both messages; they are what makes
    the refusal answerable.

    Which order blocks which is decided above this line and does not depend
    on ``readable`` at all: the caller is refused exactly when they were
    refused before, and only the wording of the refusal changes.

    The constraints are locked before the orders are read. Two starts on two
    members have no order in common, so they meet here: the second waits, and
    then finds the order that the first started.
    """
    binding = select(ConstraintMember.constraint_id).where(
        ConstraintMember.asset_id == order.asset_id
    )
    lock_rows(
        session,
        Constraint,
        Constraint.kind == ConstraintKind.MUTUAL_EXCLUSIVE_MAINTENANCE.value,
        Constraint.status == ConstraintStatus.ACTIVE.value,
        Constraint.id.in_(binding),
    )
    sibling = aliased(ConstraintMember)
    row = session.execute(
        select(Constraint, MaintenanceOrder)
        .join(ConstraintMember, ConstraintMember.constraint_id == Constraint.id)
        .join(sibling, sibling.constraint_id == Constraint.id)
        .join(MaintenanceOrder, MaintenanceOrder.asset_id == sibling.asset_id)
        .where(
            Constraint.kind == ConstraintKind.MUTUAL_EXCLUSIVE_MAINTENANCE.value,
            Constraint.status == ConstraintStatus.ACTIVE.value,
            ConstraintMember.asset_id == order.asset_id,
            sibling.asset_id != order.asset_id,
            MaintenanceOrder.status == MaintenanceOrderStatus.IN_PROGRESS.value,
        )
        .order_by(MaintenanceOrder.created_at, MaintenanceOrder.id)
    ).first()
    if row is None:
        return
    constraint: Constraint = row[0]
    conflicting_order: MaintenanceOrder = row[1]
    if _readable_conflict(session, conflicting_order, readable):
        raise ConflictError(
            f"Constraint {constraint.name!r} ({constraint.id}) allows only one of its member "
            f"assets under maintenance at a time; order {conflicting_order.id} "
            f"({conflicting_order.title!r}) is already in progress on asset "
            f"{conflicting_order.asset_id}.",
            error_code="maintenance_order.mutual_exclusion_conflict",
        )
    raise ConflictError(
        f"Constraint {constraint.name!r} ({constraint.id}) allows only one of its member "
        "assets under maintenance at a time; another member asset, on a site your grants "
        "do not cover, already has an order in progress. That order is not named here "
        "because you may not read it: wait for it to finish, or ask somebody whose grants "
        "reach that site.",
        error_code="maintenance_order.mutual_exclusion_conflict",
    )


def _check_permit(
    session: Session, order: MaintenanceOrder, required_from: AssetCriticality | None
) -> None:
    """Refuse to start work that nobody has authorized, if its asset asks for a permit.

    The permit is locked, so a request that closes or revokes it at the same time
    waits for this start, or this start sees what that request left.
    """
    asset = session.get_one(Asset, order.asset_id)
    if required_from is None or not AssetCriticality(asset.criticality).reaches(required_from):
        return
    issued = lock_rows(
        session,
        WorkPermit,
        WorkPermit.order_id == order.id,
        WorkPermit.status == WorkPermitStatus.ISSUED.value,
    )
    if not issued:
        raise ConflictError(
            "The maintenance order has no issued work permit, and work on its asset needs one "
            "before it starts; request a permit on the order and have somebody else issue it.",
            error_code="maintenance_order.permit_required",
        )


def _check_no_issued_permit(session: Session, order: MaintenanceOrder, ending: str) -> None:
    """Refuse to end the order while somebody is authorized to work on it.

    The permit is not closed or revoked here. Either one states how the work was
    left, and only a person can say that.
    """
    issued_permits = session.scalar(
        select(func.count())
        .select_from(WorkPermit)
        .where(
            WorkPermit.order_id == order.id,
            WorkPermit.status == WorkPermitStatus.ISSUED.value,
        )
    )
    if issued_permits:
        raise ConflictError(
            "The maintenance order still has an issued work permit open; "
            f"close or revoke the permit before {ending} the order.",
            error_code="maintenance_order.open_permit",
        )


def transition_order(
    session: Session,
    actor: str,
    order: MaintenanceOrder,
    to_status: MaintenanceOrderStatus,
    readable: ColumnElement[bool],
    *,
    notes: str | None = None,
    permit_required_from: AssetCriticality | None = AssetCriticality.LOW,
) -> MaintenanceOrder:
    """Move the order to ``to_status``, enforcing the guards on the way.

    ``readable`` is the caller's read filter for maintenance orders, the
    same one :func:`read_order` takes. Only the start guard consults it, and
    only to decide how much of a blocking order it may describe; it is
    required rather than defaulted so no future caller can forget it and
    quietly widen what a refusal discloses.

    Only a start consults ``permit_required_from``, the criticality from which
    an asset needs an issued permit, or ``None`` if no asset does. Its default
    is the strict rule: a caller that forgets it is refused, not let through.

    Everything is decided on the order as it is once it is locked, not as the
    request first read it.
    """
    if to_status is MaintenanceOrderStatus.IN_PROGRESS:
        # A new constraint on the asset waits for this start. Otherwise this
        # start would miss the constraint, and one on another member this order.
        lock_row(session, Asset, order.asset_id, exclusive=False)
    lock_row(session, MaintenanceOrder, order.id, exclusive=True)
    current = MaintenanceOrderStatus(order.status)
    allowed = ORDER_TRANSITIONS[current]
    if to_status not in allowed:
        allowed_names = ", ".join(sorted(status.value for status in allowed)) or "none"
        raise ConflictError(
            f"Maintenance order status cannot change from {current.value!r} to "
            f"{to_status.value!r}; allowed: {allowed_names}.",
            error_code="maintenance_order.invalid_transition",
        )
    if to_status is MaintenanceOrderStatus.IN_PROGRESS:
        _check_permit(session, order, permit_required_from)
        _check_mutual_exclusion(session, order, readable)
    if to_status in _ENDING_THE_ORDER:
        _check_no_issued_permit(session, order, _ENDING_THE_ORDER[to_status])
    cleaned_notes = notes.strip() if notes is not None else None
    if to_status is MaintenanceOrderStatus.DONE and not cleaned_notes:
        raise RuleViolationError(
            "Completion notes are required to complete a maintenance order.",
            error_code="maintenance_order.completion_notes_required",
        )
    before: dict[str, Any] = {"status": current.value}
    after: dict[str, Any] = {"status": to_status.value}
    if cleaned_notes:
        before["completion_notes"] = order.completion_notes
        after["completion_notes"] = cleaned_notes
        order.completion_notes = cleaned_notes
    order.status = to_status.value
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=order.id,
        action="status_changed",
        site_id=order.site_id,
        before=before,
        after=after,
    )
    session.commit()
    return order
