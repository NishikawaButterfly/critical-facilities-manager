"""Asset inventory services."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..domain import (
    ASSET_TRANSITIONS,
    COMMISSIONING_TRANSITIONS,
    INCIDENT_TRANSITIONS,
    ORDER_TRANSITIONS,
    PUNCH_ITEM_TRANSITIONS,
    AssetCriticality,
    AssetStatus,
    PunchItemSeverity,
    WorkPermitStatus,
    open_statuses,
)
from ..errors import ConflictError, NotFoundError
from ..models import (
    Asset,
    CommissioningTest,
    Incident,
    Location,
    MaintenanceOrder,
    PunchItem,
    WorkPermit,
    utc_now,
)
from .locations import resolve_site_id
from .locks import lock_row
from .unique_keys import flush_unique

ENTITY_TYPE = "asset"


def asset_snapshot(asset: Asset) -> dict[str, Any]:
    return {
        "id": asset.id,
        "tag": asset.tag,
        "name": asset.name,
        "asset_type": asset.asset_type,
        "criticality": asset.criticality,
        "status": asset.status,
        "location_id": asset.location_id,
        "site_id": asset.site_id,
    }


def _not_found(asset_id: str) -> NotFoundError:
    return NotFoundError(f"Asset {asset_id} was not found.", error_code="asset.not_found")


def read_asset(session: Session, asset_id: str, readable: ColumnElement[bool]) -> Asset:
    """The asset addressed by ``asset_id``, if this request may read it.

    An asset outside the caller's grants answers exactly what a missing one
    answers, down to the message: the existence of another site's asset is
    itself information the caller has no grant for.
    """
    asset = session.scalar(select(Asset).where(Asset.id == asset_id, readable))
    if asset is None:
        raise _not_found(asset_id)
    return asset


def asset_to_change(session: Session, asset_id: str, readable: ColumnElement[bool]) -> Asset:
    """The asset that a write addresses, locked until the transaction ends.

    A move decides who may write on an asset and where new work on it goes. So
    a request that waited for one judges the asset as the move left it, and
    nobody creates work on it while it is moving.
    """
    asset = lock_row(session, Asset, asset_id, readable, exclusive=True)
    if asset is None:
        raise _not_found(asset_id)
    return asset


def _open_work(session: Session, asset: Asset) -> dict[str, int]:
    """How many unfinished records of each kind the asset has on its site.

    A permit that is only requested does not count once its order is finished,
    because it can no longer be issued.
    """
    open_orders = MaintenanceOrder.status.in_(open_statuses(ORDER_TRANSITIONS))
    unfinished = {
        "maintenance orders": select(MaintenanceOrder.id).where(
            MaintenanceOrder.asset_id == asset.id,
            MaintenanceOrder.site_id == asset.site_id,
            open_orders,
        ),
        "work permits": select(WorkPermit.id)
        .join(MaintenanceOrder, MaintenanceOrder.id == WorkPermit.order_id)
        .where(
            MaintenanceOrder.asset_id == asset.id,
            WorkPermit.site_id == asset.site_id,
            or_(
                WorkPermit.status == WorkPermitStatus.ISSUED.value,
                and_(WorkPermit.status == WorkPermitStatus.REQUESTED.value, open_orders),
            ),
        ),
        "incidents": select(Incident.id).where(
            Incident.asset_id == asset.id,
            Incident.site_id == asset.site_id,
            Incident.status.in_(open_statuses(INCIDENT_TRANSITIONS)),
        ),
        "commissioning tests": select(CommissioningTest.id).where(
            CommissioningTest.asset_id == asset.id,
            CommissioningTest.site_id == asset.site_id,
            CommissioningTest.status.in_(open_statuses(COMMISSIONING_TRANSITIONS)),
        ),
        "punch items": select(PunchItem.id).where(
            PunchItem.asset_id == asset.id,
            PunchItem.site_id == asset.site_id,
            PunchItem.status.in_(open_statuses(PUNCH_ITEM_TRANSITIONS)),
        ),
    }
    counts = {
        kind: session.scalar(select(func.count()).select_from(ids.subquery())) or 0
        for kind, ids in unfinished.items()
    }
    return {kind: count for kind, count in counts.items() if count}


def _check_no_open_work(session: Session, asset: Asset) -> None:
    """Refuse to move an asset away from work that is not finished.

    Records stay on the site where they were created. What is still open would
    be left on a site that the equipment is no longer on.
    """
    counts = _open_work(session, asset)
    if counts:
        listed = ", ".join(f"{kind}: {count}" for kind, count in counts.items())
        raise ConflictError(
            f"Asset {asset.tag!r} cannot move to another site while it has open work on "
            f"its current site ({listed}); finish, cancel or close that work first.",
            error_code="asset.has_open_work",
        )


def _tag_taken(tag: str) -> ConflictError:
    return ConflictError(
        f"Asset tag {tag!r} is already used within the same site.",
        error_code="asset.duplicate_tag",
    )


def _check_tag_free(
    session: Session,
    *,
    site_id: str,
    tag: str,
    exclude_id: str | None = None,
) -> None:
    conditions = [Asset.site_id == site_id, Asset.tag == tag]
    if exclude_id is not None:
        conditions.append(Asset.id != exclude_id)
    duplicate_count = session.scalar(select(func.count()).select_from(Asset).where(*conditions))
    if duplicate_count:
        raise _tag_taken(tag)


def create_asset(
    session: Session,
    actor: str,
    *,
    tag: str,
    name: str,
    asset_type: str,
    criticality: AssetCriticality,
    location: Location,
    status: AssetStatus,
) -> Asset:
    site_id = resolve_site_id(session, location)
    _check_tag_free(session, site_id=site_id, tag=tag)
    asset = Asset(
        tag=tag,
        name=name,
        asset_type=asset_type,
        criticality=criticality.value,
        status=status.value,
        location_id=location.id,
        site_id=site_id,
    )
    session.add(asset)
    flush_unique(session, _tag_taken(tag))
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=asset.id,
        action="created",
        site_id=asset.site_id,
        before=None,
        after=asset_snapshot(asset),
    )
    session.commit()
    return asset


def _record_transfer(
    session: Session, actor: str, before: dict[str, Any], after: dict[str, Any]
) -> None:
    """Record a move between two sites: an entry on each, without the other's side.

    Each entry has the whole asset as it was on its own site. What says that
    they are one move is a number of its own, which names neither site.
    """
    link = {"transfer_id": str(uuid4())}
    now = utc_now()
    for action, side, was, became in (
        ("transferred_out", before, before, link),
        ("transferred_in", after, link, after),
    ):
        record_audit(
            session,
            actor=actor,
            entity_type=ENTITY_TYPE,
            entity_id=side["id"],
            action=action,
            site_id=side["site_id"],
            before=was,
            after=became,
            occurred_at=now,
        )


def update_asset(
    session: Session,
    actor: str,
    asset: Asset,
    updates: dict[str, Any],
    *,
    destination: Location | None = None,
) -> Asset:
    """Change an asset's own fields, and its location if there is a destination.

    The asset has to come from :func:`asset_to_change`.
    """
    changes_before: dict[str, Any] = {}
    changes_after: dict[str, Any] = {}

    def stage(field_name: str, new_value: Any) -> None:
        old_value = getattr(asset, field_name)
        if old_value != new_value:
            changes_before[field_name] = old_value
            changes_after[field_name] = new_value

    if destination is not None:
        stage("location_id", destination.id)
        stage("site_id", resolve_site_id(session, destination))
    for field_name in ("tag", "name", "asset_type"):
        if field_name in updates:
            stage(field_name, updates[field_name])
    if "criticality" in updates:
        stage("criticality", AssetCriticality(updates["criticality"]).value)
    if not changes_after:
        return asset
    if "site_id" in changes_after:
        _check_no_open_work(session, asset)
    if "site_id" in changes_after or "tag" in changes_after:
        _check_tag_free(
            session,
            site_id=changes_after.get("site_id", asset.site_id),
            tag=changes_after.get("tag", asset.tag),
            exclude_id=asset.id,
        )
    as_it_was = asset_snapshot(asset)
    for field_name, new_value in changes_after.items():
        setattr(asset, field_name, new_value)
    flush_unique(session, _tag_taken(asset.tag))
    if "site_id" in changes_after:
        _record_transfer(session, actor, as_it_was, asset_snapshot(asset))
    else:
        record_audit(
            session,
            actor=actor,
            entity_type=ENTITY_TYPE,
            entity_id=asset.id,
            action="updated",
            site_id=asset.site_id,
            before=changes_before,
            after=changes_after,
        )
    session.commit()
    return asset


def _check_no_blocking_punch_item(session: Session, asset: Asset) -> None:
    """Refuse to put the asset into service while a blocking problem on it is unsolved.

    The asset is locked, so nobody raises one meanwhile. An item on the location
    of the asset does not count, nor one that an earlier move left on another site.
    """
    unsolved = session.scalar(
        select(func.count())
        .select_from(PunchItem)
        .where(
            PunchItem.asset_id == asset.id,
            PunchItem.site_id == asset.site_id,
            PunchItem.severity == PunchItemSeverity.BLOCKING.value,
            PunchItem.status.in_(open_statuses(PUNCH_ITEM_TRANSITIONS)),
        )
    )
    if unsolved:
        raise ConflictError(
            f"Asset {asset.tag!r} cannot become operational while it has blocking punch items "
            f"that are not closed ({unsolved}); close them first.",
            error_code="asset.blocking_punch_items",
        )


def transition_asset(
    session: Session,
    actor: str,
    asset: Asset,
    to_status: AssetStatus,
) -> Asset:
    """Move the asset to ``to_status``. It has to come from :func:`asset_to_change`."""
    current = AssetStatus(asset.status)
    allowed = ASSET_TRANSITIONS[current]
    if to_status not in allowed:
        allowed_names = ", ".join(sorted(status.value for status in allowed)) or "none"
        raise ConflictError(
            f"Asset status cannot change from {current.value!r} to {to_status.value!r}; "
            f"allowed: {allowed_names}.",
            error_code="asset.invalid_transition",
        )
    if to_status is AssetStatus.OPERATIONAL:
        _check_no_blocking_punch_item(session, asset)
    asset.status = to_status.value
    record_audit(
        session,
        actor=actor,
        entity_type=ENTITY_TYPE,
        entity_id=asset.id,
        action="status_changed",
        site_id=asset.site_id,
        before={"status": current.value},
        after={"status": to_status.value},
    )
    session.commit()
    return asset
