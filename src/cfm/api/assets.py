"""Asset inventory endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..authz import SiteAccess, site_of_location
from ..domain import AssetCriticality, AssetStatus
from ..models import Asset, Location
from ..schemas import AssetCreate, AssetResponse, AssetTransition, AssetUpdate, Page
from ..services.assets import (
    asset_to_change,
    create_asset,
    read_asset,
    transition_asset,
    update_asset,
)
from ..services.references import referenced
from .deps import ActorDep, PageDep, SessionDep, SiteAccessDep
from .serializers import asset_response

router = APIRouter(prefix="/assets", tags=["assets"])


def _destination(session: Session, access: SiteAccess, location_id: str) -> Location:
    """The location that a request puts an asset in."""
    location = referenced(
        session,
        Location,
        location_id,
        access.readable(Location),
        name="Location",
        error_code="asset.location_not_found",
    )
    access.require_site(site_of_location(session, location))
    return location


@router.post("", response_model=AssetResponse, status_code=201)
def create_asset_endpoint(
    payload: AssetCreate,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
) -> AssetResponse:
    location = _destination(session, access, payload.location_id)
    asset = create_asset(
        session,
        actor,
        tag=payload.tag,
        name=payload.name,
        asset_type=payload.asset_type,
        criticality=payload.criticality,
        location=location,
        status=payload.status,
    )
    return asset_response(asset)


@router.get("", response_model=Page[AssetResponse])
def list_assets(
    session: SessionDep,
    page: PageDep,
    access: SiteAccessDep,
    *,
    location_id: Annotated[str | None, Query()] = None,
    site_id: Annotated[str | None, Query()] = None,
    status: Annotated[AssetStatus | None, Query()] = None,
    criticality: Annotated[AssetCriticality | None, Query()] = None,
) -> Page[AssetResponse]:
    readable = access.readable(Asset)
    query = select(Asset).where(readable)
    count_query = select(func.count()).select_from(Asset).where(readable)
    if location_id is not None:
        query = query.where(Asset.location_id == location_id)
        count_query = count_query.where(Asset.location_id == location_id)
    if site_id is not None:
        query = query.where(Asset.site_id == site_id)
        count_query = count_query.where(Asset.site_id == site_id)
    if status is not None:
        query = query.where(Asset.status == status.value)
        count_query = count_query.where(Asset.status == status.value)
    if criticality is not None:
        query = query.where(Asset.criticality == criticality.value)
        count_query = count_query.where(Asset.criticality == criticality.value)
    total = session.scalar(count_query) or 0
    assets = session.scalars(
        query.order_by(Asset.created_at, Asset.id).offset(page.offset).limit(page.limit)
    ).all()
    return Page[AssetResponse](
        items=[asset_response(asset) for asset in assets],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{asset_id}", response_model=AssetResponse)
def get_asset_endpoint(asset_id: str, session: SessionDep, access: SiteAccessDep) -> AssetResponse:
    return asset_response(read_asset(session, asset_id, access.readable(Asset)))


@router.patch("/{asset_id}", response_model=AssetResponse)
def update_asset_endpoint(
    asset_id: str,
    payload: AssetUpdate,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
) -> AssetResponse:
    asset = asset_to_change(session, asset_id, access.readable(Asset))
    access.require_site(asset.site_id)
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    destination = None
    if updates.get("location_id", asset.location_id) != asset.location_id:
        # Moving an asset needs authority over the destination site as well.
        destination = _destination(session, access, updates["location_id"])
    return asset_response(update_asset(session, actor, asset, updates, destination=destination))


@router.post("/{asset_id}/transition", response_model=AssetResponse)
def transition_asset_endpoint(
    asset_id: str,
    payload: AssetTransition,
    session: SessionDep,
    actor: ActorDep,
    access: SiteAccessDep,
) -> AssetResponse:
    asset = asset_to_change(session, asset_id, access.readable(Asset))
    access.require_site(asset.site_id)
    return asset_response(transition_asset(session, actor, asset, payload.to_status))
