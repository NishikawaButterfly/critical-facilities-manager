"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import difflib
import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    SettingsConfigDict,
)

from .domain import AssetCriticality

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="CFM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Critical Facilities Manager API"
    api_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./cfm.db"
    db_auto_upgrade: bool = False
    docs_enabled: bool = True
    # Serve the bundled web frontend at /ui/ (and redirect / and /ui to it).
    # Turn it off for deployments that want the API surface and nothing else.
    web_enabled: bool = True
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:5173",
        ]
    )
    # Failed token authentications per source before the source is locked
    # out; zero disables the limiter entirely.
    auth_max_failures: int = Field(default=10, ge=0)
    # Sliding window, in seconds, within which failures accumulate.
    auth_failure_window_seconds: int = Field(default=60, ge=1)
    # How long, in seconds, a locked source stays rejected with 429.
    auth_lockout_seconds: int = Field(default=300, ge=1)
    # Trust exactly one operator-controlled reverse proxy in front of the
    # app: attribute authentication failures to the rightmost entry of
    # X-Forwarded-For (the address the proxy appended) instead of the
    # reported client address. Off by default because the header is
    # client-writable — and while it is off, every request that carries
    # the header with a value counts against the address it reports and,
    # since that address cannot be believed, against one shared lockout
    # bucket as well (see cfm.ratelimit.client_sources).
    trusted_proxy: bool = False
    # Root directory of the content-addressed evidence store, created on
    # demand. Local filesystem only for now; an S3-compatible remote
    # backend is future work behind the same store interface.
    evidence_dir: Path = Path("./evidence")
    # Upper bound, in mebibytes, on one uploaded evidence file. The default
    # comfortably covers site photos, scanned certificates, and PDF test
    # reports while keeping the memory that download verification buffers
    # bounded; deployments that need large videos should raise it (and its
    # costs) deliberately.
    evidence_max_mb: int = Field(default=25, ge=1)
    # An order starts only with an issued work permit if its asset is at least
    # this critical. The default covers every asset. With "never" any order
    # starts without a permit.
    permit_required_from: Literal["low", "medium", "high", "critical", "never"] = "low"

    @property
    def permit_threshold(self) -> AssetCriticality | None:
        """The criticality from which work needs a permit, or ``None`` if no work does."""
        if self.permit_required_from == "never":
            return None
        return AssetCriticality(self.permit_required_from)

    @field_validator("api_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        if (
            not value
            or value == "/"
            or not value.startswith("/")
            or value.endswith("/")
            or "//" in value
        ):
            raise ValueError(
                "api_prefix must be a non-root path such as '/api/v1' without a trailing slash"
            )
        return value


def _report_unknown_names() -> None:
    """Warn of each ``CFM_`` name that sets nothing.

    A misspelled setting would otherwise run on its default without a word. The
    names come from the same sources as the settings. Their values are left out,
    because one can hold a password.
    """
    known = {f"CFM_{field}".upper() for field in Settings.model_fields}
    given = {
        name.upper()
        for source in (EnvSettingsSource(Settings), DotEnvSettingsSource(Settings))
        for name in source.env_vars
    }
    for name in sorted(given - known):
        if name.startswith("CFM_"):
            similar = difflib.get_close_matches(name, known, n=1, cutoff=0.8)
            hint = f" Did you mean {similar[0]}?" if similar else ""
            logger.warning(
                "%s is not a setting of this release, so it has no effect.%s", name, hint
            )


@lru_cache
def get_settings() -> Settings:
    """The settings of this process, read once."""
    _report_unknown_names()
    return Settings()
