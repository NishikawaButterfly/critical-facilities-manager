"""System endpoints."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from .. import __version__
from ..schemas import HealthResponse
from .deps import EvidenceStoreDep, SessionDep, SettingsDep

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse)
def health(session: SessionDep, store: EvidenceStoreDep, settings: SettingsDep) -> HealthResponse:
    """Whether the database answers and the evidence directory has room for an upload."""
    session.execute(text("SELECT 1"))
    store.check(room_for=settings.evidence_max_mb * 1024 * 1024)
    return HealthResponse(status="ok", version=__version__, database="ok", evidence="ok")
