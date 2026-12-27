"""Location hierarchy services."""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..domain import LOCATION_PARENT_KIND, LocationKind
from ..errors import ConflictError, NotFoundError, RuleViolationError
from ..models import (
    Asset,
    CommissioningTest,
    Incident,
    Location,
    MaintenanceOrder,
    PunchItem,
    SiteGrant,
    WorkPermit,
)
from .locks import lock_row
from .unique_keys import flush_unique

ENTITY_TYPE = "location"


def location_snapshot(location: Location) -> dict[str, Any]:
    return {
        "id": location.id,
        "kind": location.kind,
        "code": location.code,
        "name": location.name,
        "parent_id": location.parent_id,
    }


def _not_found(location_id: str) -> NotFoundError:
    return NotFoundError(f"Location {location_id} was not found.", error_code="location.not_found")


def read_location(session: Session, location_id: str, readable: ColumnElement[bool]) -> Location:
    """The location addressed by ``location_id``, if this request may read it.

    A location under a site the caller holds no grant for answers exactly
    what a missing one answers.
    """
    location = session.scalar(select(Location).where(Location.id == location_id, readable))
    if location is None:
        raise _not_found(location_id)
    return location


def resolve_site_id(session: Session, location: Location) -> str:
    """Walk up the hierarchy to the site a location ultimately belongs to."""
    current = location
    while current.parent_id is not None:
        parent = session.get(Location, current.parent_id)
        if parent is None:  # pragma: no cover - foreign keys keep parents present
            raise NotFoundError(
                f"Parent location {current.parent_id} was not found.",
                error_code="location.parent_not_found",
            )
        current = parent
    return current.id


def _code_taken(parent_id: str | None, code: str) -> ConflictError:
    scope = "at the top level" if parent_id is None else "under the same parent"
    return ConflictError(
        f"Location code {code!r} already exists {scope}.",
        error_code="location.duplicate_code",
    )


def _check_code_free(
    session: Session,
    *,
    parent_id: str | None,
    code: str,
    exclude_id: str | None = None,
) -> None:
    conditions = [Location.code == code]
    if parent_id is None:
        conditions.append(Location.parent_id.is_(None))
    else:
        conditions.append(Location.parent_id == parent_id)
    if exclude_id is not None:
        conditions.append(Location.id != exclude_id)
    duplicate_count = session.scalar(select(func.count()).select_from(Location).where(*conditions))
    if duplicate_count:
        raise _code_taken(parent_id, code)


def check_parent_given(kind: LocationKind, *, given: bool) -> None:
    """A site has no parent and everything else has one. It takes no lookup to tell."""
    expected_parent = LOCATION_PARENT_KIND[kind]
    if expected_parent is None and given:
        raise RuleViolationError(
            "A site must not have a parent location.",
            error_code="location.invalid_parent_kind",
        )
    if expected_parent is not None and not given:
        raise RuleViolationError(
            f"A {kind.value} requires a {expected_parent.value} parent.",
            error_code="location.parent_required",
        )


def create_location(
    session: Session,
    actor: str,
    *,
    kind: LocationKind,
    code: str,
    name: str,
    parent: Location | None,
) -> Location:
    check_parent_given(kind, given=parent is not None)
    expected_parent = LOCATION_PARENT_KIND[kind]
    if parent is not None and expected_parent is not None and parent.kind != expected_parent.value:
        raise RuleViolationError(
            f"A {kind.value} must be created under a {expected_parent.value}; "
            f"{parent.code!r} is a {parent.kind}.",
            error_code="location.invalid_parent_kind",
        )
    parent_id = None if parent is None else parent.id
    _check_code_free(session, parent_id=parent_id, code=code)
    location = Location(kind=kind.value, code=code, name=name, parent_id=parent_id)
    session.add(location)
    flush_unique(session, _code_taken(parent_id, code))
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=location.id,
        action="created",
        site_id=resolve_site_id(session, location),
        before=None,
        after=location_snapshot(location),
    )
    session.commit()
    return location


def update_location(
    session: Session,
    actor: str,
    location: Location,
    updates: dict[str, Any],
) -> Location:
    if lock_row(session, Location, location.id, exclusive=True) is None:
        raise _not_found(location.id)
    changes_before: dict[str, Any] = {}
    changes_after: dict[str, Any] = {}
    for field_name in ("code", "name"):
        if field_name not in updates:
            continue
        old_value = getattr(location, field_name)
        new_value = updates[field_name]
        if old_value != new_value:
            changes_before[field_name] = old_value
            changes_after[field_name] = new_value
    if not changes_after:
        return location
    if "code" in changes_after:
        _check_code_free(
            session,
            parent_id=location.parent_id,
            code=changes_after["code"],
            exclude_id=location.id,
        )
    for field_name, new_value in changes_after.items():
        setattr(location, field_name, new_value)
    flush_unique(session, _code_taken(location.parent_id, location.code))
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=location.id,
        action="updated",
        site_id=resolve_site_id(session, location),
        before=changes_before,
        after=changes_after,
    )
    session.commit()
    return location


def delete_location(session: Session, actor: str, location: Location) -> None:
    """Delete a location that nothing refers to.

    The lock comes before the counts: a request that is adding a reference
    finishes first and is counted, and a later one finds the location gone.
    """
    if lock_row(session, Location, location.id, exclusive=True) is None:
        raise _not_found(location.id)
    child_count = session.scalar(
        select(func.count()).select_from(Location).where(Location.parent_id == location.id)
    )
    if child_count:
        raise ConflictError(
            f"Location {location.code!r} still has child locations.",
            error_code="location.has_children",
        )
    asset_count = session.scalar(
        select(func.count())
        .select_from(Asset)
        .where(or_(Asset.location_id == location.id, Asset.site_id == location.id))
    )
    if asset_count:
        raise ConflictError(
            f"Location {location.code!r} still has assets assigned to it.",
            error_code="location.has_assets",
        )
    punch_item_count = session.scalar(
        select(func.count()).select_from(PunchItem).where(PunchItem.location_id == location.id)
    )
    if punch_item_count:
        raise ConflictError(
            f"Location {location.code!r} is still referenced by punch items; "
            "those are never deleted, so it stays.",
            error_code="location.has_punch_items",
        )
    for record in (MaintenanceOrder, WorkPermit, Incident, CommissioningTest, PunchItem):
        if session.scalar(select(exists().where(record.site_id == location.id))):
            raise ConflictError(
                f"Location {location.code!r} is the site of maintenance or commissioning "
                "records; those are never deleted, so it stays.",
                error_code="location.has_records",
            )
    grant_count = session.scalar(
        select(func.count()).select_from(SiteGrant).where(SiteGrant.site_id == location.id)
    )
    if grant_count:
        raise ConflictError(
            f"Location {location.code!r} is still referenced by site grants; "
            "delete those grants first.",
            error_code="location.has_site_grants",
        )
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=location.id,
        action="deleted",
        site_id=resolve_site_id(session, location),
        before=location_snapshot(location),
        after=None,
    )
    session.delete(location)
    session.commit()
