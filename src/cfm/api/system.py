"""System endpoints."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from .. import __version__
from ..schemas import HealthResponse
from .deps import SessionDep

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse)
def health(session: SessionDep) -> HealthResponse:
    session.execute(text("SELECT 1"))
    return HealthResponse(status="ok", version=__version__, database="ok")
