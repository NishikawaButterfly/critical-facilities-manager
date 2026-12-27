from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError

from cfm import __version__
from cfm.config import Settings, get_settings

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = {f"CFM_{field}".upper() for field in Settings.model_fields}


@pytest.fixture
def clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """No ``CFM_`` variable, no ``.env`` file, and no settings read before."""
    for name in list(os.environ):
        if name.upper().startswith("CFM_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_default_settings() -> None:
    settings = Settings(_env_file=None)
    assert settings.api_prefix == "/api/v1"
    assert settings.database_url == "sqlite:///./cfm.db"
    assert settings.db_auto_upgrade is False
    assert settings.docs_enabled is True
    # Asserted against the package's own version so a release bumps one
    # place; the point of the setting is that the API reports what is
    # installed, not that it reports any particular literal.
    assert settings.app_version == __version__


@pytest.mark.parametrize("prefix", ["", "/", "api", "/api/", "/api//v1"])
def test_api_prefix_rejects_invalid_values(prefix: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, api_prefix=prefix)


def test_auth_throttle_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.auth_max_failures == 10
    assert settings.auth_failure_window_seconds == 60
    assert settings.auth_lockout_seconds == 300
    assert settings.trusted_proxy is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("auth_max_failures", -1),
        ("auth_failure_window_seconds", 0),
        ("auth_lockout_seconds", 0),
    ],
)
def test_auth_throttle_rejects_invalid_values(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


def test_work_on_every_asset_needs_a_permit_unless_set_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings(_env_file=None).model_dump().get("permit_required_from") == "low"
    monkeypatch.setenv("CFM_PERMIT_REQUIRED_FROM", "high")
    assert Settings(_env_file=None).model_dump().get("permit_required_from") == "high"
    monkeypatch.setenv("CFM_PERMIT_REQUIRED_FROM", "sometimes")
    with pytest.raises(ValidationError, match="'critical' or 'never'"):
        Settings(_env_file=None)


@pytest.mark.usefixtures("clean_environment")
def test_a_name_that_is_no_setting_is_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    Path(".env").write_text(
        "CFM_EVIDENCE_DRI=/srv/evidence\ncfm_docs_enabled=false\nANOTHER_PROGRAM=1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CFM_DATABSE_URL", "postgresql+psycopg://cfm:a-password@db/cfm")
    monkeypatch.setenv("CFM_SOMETHING_ELSE", "1")
    monkeypatch.setenv("CFM_WEB_ENABLED", "false")

    settings = get_settings()

    assert settings.docs_enabled is False
    assert settings.web_enabled is False
    told = [record.getMessage() for record in caplog.records]
    assert [line.split()[0] for line in told] == [
        "CFM_DATABSE_URL",
        "CFM_EVIDENCE_DRI",
        "CFM_SOMETHING_ELSE",
    ]
    assert all("is not a setting" in line for line in told)
    assert told[0].endswith("Did you mean CFM_DATABASE_URL?")
    assert told[1].endswith("Did you mean CFM_EVIDENCE_DIR?")
    assert "Did you mean" not in told[2]
    assert "a-password" not in caplog.text


@pytest.mark.usefixtures("clean_environment")
def test_settings_with_the_right_names_are_not_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    Path(".env").write_bytes((ROOT / ".env.example").read_bytes())
    monkeypatch.setenv("CFM_DOCS_ENABLED", "false")
    assert get_settings().docs_enabled is False
    assert caplog.records == []


def test_the_alembic_command_reports_them_too(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "alembic", "current"]
    environment = os.environ | {
        "CFM_DATABASE_URL": f"sqlite:///{(tmp_path / 'cfm.db').as_posix()}",
        "CFM_EVIDENCE_DRI": "/srv/evidence",
    }
    run = subprocess.run(  # noqa: S603 - this interpreter and a fixed command
        command, cwd=ROOT, env=environment, capture_output=True, text=True, check=True
    )
    assert "CFM_EVIDENCE_DRI is not a setting" in run.stderr


@pytest.fixture
def claims_another_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CFM_APP_VERSION", "99.9.9")


@pytest.mark.anyio
@pytest.mark.usefixtures("claims_another_version")
async def test_the_environment_does_not_change_the_version(
    app: FastAPI, client: AsyncClient
) -> None:
    health = (await client.get("/api/v1/health")).json()
    page = (await client.get("/ui/config.json")).json()
    versions = [health["version"], page["app_version"], app.openapi()["info"]["version"]]
    assert versions == [__version__] * 3


def test_the_example_file_has_every_setting_at_its_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert set(re.findall(r"^(CFM_\w+)=", example, re.MULTILINE)) == SETTINGS
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert Settings(_env_file=ROOT / ".env.example") == Settings(_env_file=None)


def test_the_manual_has_every_setting() -> None:
    chapter = (ROOT / "docs" / "admin-guide" / "02-configuration.md").read_text(encoding="utf-8")
    table = chapter.partition("## The settings\n")[2].partition("\n## ")[0]
    assert set(re.findall(r"^\| `(CFM_\w+)` \|", table, re.MULTILINE)) == SETTINGS


def test_environment_prefix_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CFM_DATABASE_URL", "postgresql+psycopg://cfm:cfm@db:5432/cfm")
    monkeypatch.setenv("CFM_DOCS_ENABLED", "false")
    settings = Settings(_env_file=None)
    assert settings.database_url == "postgresql+psycopg://cfm:cfm@db:5432/cfm"
    assert settings.docs_enabled is False
