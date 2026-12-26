"""Operational constraint services.

Constraints are created and retired, never edited. The enforcement of the
``mutual_exclusive_maintenance`` kind lives in the maintenance service,
next to the open-permit guard, so every path that starts an order passes
through it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..domain import CONSTRAINT_TRANSITIONS, ConstraintKind, ConstraintStatus
from ..errors import ConflictError, NotFoundError, RuleViolationError
from ..models import Asset, Constraint, ConstraintMember
from .assets import ENTITY_TYPE as ASSET_ENTITY_TYPE
from .locks import lock_row

ENTITY_TYPE = "constraint"

MINIMUM_ENFORCED_MEMBERS = 2


def constraint_snapshot(constraint: Constraint) -> dict[str, Any]:
    return {
        "id": constraint.id,
        "kind": constraint.kind,
        "name": constraint.name,
        "description": constraint.description,
        "status": constraint.status,
        "asset_ids": [member.asset_id for member in constraint.members],
    }


def _member_assets(session: Session, asset_ids: list[str], *, exclusive: bool) -> list[Asset]:
    """The assets that a constraint binds, none of which can move until it is recorded.

    They are locked in the order of their ids, so that two requests which name
    the same assets do not wait for each other. A new constraint takes them
    exclusively, because a start relies on the constraints of its asset.
    """
    found = {
        asset_id: lock_row(session, Asset, asset_id, exclusive=exclusive)
        for asset_id in sorted(asset_ids)
    }
    assets: list[Asset] = []
    for asset_id in asset_ids:
        asset = found[asset_id]
        if asset is None:
            raise RuleViolationError(
                f"Asset {asset_id} was not found.",
                error_code="constraint.asset_not_found",
            )
        assets.append(asset)
    return assets


def _record_on_members(
    session: Session, actor: str, constraint: Constraint, assets: list[Asset], *, joined: bool
) -> None:
    """Record on each asset, for the readers of its site, that the constraint binds it or did.

    The constraint's own entry names all of its members, so it stays the
    installation's. These name the constraint and no other asset.
    """
    bound = {
        "constraint_id": constraint.id,
        "kind": constraint.kind,
        "name": constraint.name,
    }
    for asset in assets:
        record_audit(
            session,
            actor=actor,
            entity_type=ASSET_ENTITY_TYPE,
            entity_id=asset.id,
            action="constraint_joined" if joined else "constraint_retired",
            site_id=asset.site_id,
            before=None if joined else bound,
            after=bound if joined else None,
        )


def read_constraint(
    session: Session, constraint_id: str, readable: ColumnElement[bool]
) -> Constraint:
    """The constraint addressed by ``constraint_id``, if this request may read it.

    One that binds only assets outside the caller's grants answers exactly
    what a missing one answers.
    """
    constraint = session.scalar(select(Constraint).where(Constraint.id == constraint_id, readable))
    if constraint is None:
        raise NotFoundError(
            f"Constraint {constraint_id} was not found.",
            error_code="constraint.not_found",
        )
    return constraint


def create_constraint(
    session: Session,
    actor: str,
    *,
    kind: ConstraintKind,
    name: str,
    description: str | None,
    asset_ids: list[str],
) -> Constraint:
    if len(set(asset_ids)) != len(asset_ids):
        raise RuleViolationError(
            "Constraint member assets must be distinct.",
            error_code="constraint.duplicate_member",
        )
    if kind is ConstraintKind.MUTUAL_EXCLUSIVE_MAINTENANCE and (
        len(asset_ids) < MINIMUM_ENFORCED_MEMBERS
    ):
        raise RuleViolationError(
            "A mutual_exclusive_maintenance constraint needs at least two member assets.",
            error_code="constraint.too_few_members",
        )
    cleaned_description = description.strip() if description is not None else None
    if kind is ConstraintKind.ADVISORY and not cleaned_description:
        raise RuleViolationError(
            "An advisory constraint carries its guidance as free text; a description is required.",
            error_code="constraint.description_required",
        )
    assets = _member_assets(session, asset_ids, exclusive=True)
    constraint = Constraint(
        kind=kind.value,
        name=name,
        description=cleaned_description,
        status=ConstraintStatus.ACTIVE.value,
    )
    session.add(constraint)
    session.flush()
    for asset_id in asset_ids:
        session.add(ConstraintMember(constraint_id=constraint.id, asset_id=asset_id))
    session.flush()
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=constraint.id,
        action="created",
        site_id=None,
        before=None,
        after=constraint_snapshot(constraint),
    )
    _record_on_members(session, actor, constraint, assets, joined=True)
    session.commit()
    return constraint


def retire_constraint(session: Session, actor: str, constraint: Constraint) -> Constraint:
    member_ids = [member.asset_id for member in constraint.members]
    assets = _member_assets(session, member_ids, exclusive=False)
    lock_row(session, Constraint, constraint.id, exclusive=True)
    current = ConstraintStatus(constraint.status)
    allowed = CONSTRAINT_TRANSITIONS[current]
    if ConstraintStatus.RETIRED not in allowed:
        allowed_names = ", ".join(sorted(status.value for status in allowed)) or "none"
        raise ConflictError(
            f"Constraint status cannot change from {current.value!r} to 'retired'; "
            f"allowed: {allowed_names}.",
            error_code="constraint.invalid_transition",
        )
    constraint.status = ConstraintStatus.RETIRED.value
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=constraint.id,
        action="status_changed",
        site_id=None,
        before={"status": current.value},
        after={"status": ConstraintStatus.RETIRED.value},
    )
    _record_on_members(session, actor, constraint, assets, joined=False)
    session.commit()
    return constraint
