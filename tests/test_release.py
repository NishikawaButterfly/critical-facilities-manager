"""One release number, and manuals whose examples come from that release.

The number is written in several files. `RELEASE` is raised first, and each
place that still states another one fails by name.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path

import pytest

import cfm
from cfm.config import Settings
from cfm.main import create_app

RELEASE = "0.3.2"

ROOT = Path(__file__).resolve().parents[1]
MANUALS = ("user-guide", "admin-guide")
CHAPTERS = sorted(path for manual in MANUALS for path in (ROOT / "docs" / manual).glob("*.md"))


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def found(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.MULTILINE)
    assert match is not None, f"nothing matches {pattern!r}"
    return match[1]


def manual_header(manual: str) -> str:
    return found(r"^\*\*Documents version (\S+)\.\*\*", read(f"docs/{manual}/README.md"))


PLACES: dict[str, Callable[[], str]] = {
    "pyproject.toml": lambda: tomllib.loads(read("pyproject.toml"))["project"]["version"],
    "cfm.__version__": lambda: cfm.__version__,
    "default of app_version": lambda: Settings.model_fields["app_version"].default,
    "OpenAPI document": lambda: create_app(Settings(_env_file=None)).version,
    "configuration chapter": lambda: found(
        r"^\| `CFM_APP_VERSION` \| `([^`]+)`", read("docs/admin-guide/02-configuration.md")
    ),
    "header of the user manual": lambda: manual_header("user-guide"),
    "header of the administrator guide": lambda: manual_header("admin-guide"),
    "newest dated section of the changelog": lambda: found(
        r"^## \[([^\]]+)\] - \d{4}-\d{2}-\d{2}$", read("CHANGELOG.md")
    ),
}


@pytest.mark.parametrize("place", PLACES)
def test_each_place_states_this_release(place: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CFM_APP_VERSION", raising=False)
    assert PLACES[place]() == RELEASE


def test_the_changelog_links_compare_this_release() -> None:
    changelog = read("CHANGELOG.md")
    compare = "https://github.com/NishikawaButterfly/critical-facilities-manager/compare"
    dated = re.findall(r"^## \[([^\]]+)\] - ", changelog, re.MULTILINE)
    assert dated[0] == RELEASE
    assert f"\n[Unreleased]: {compare}/v{RELEASE}...HEAD\n" in changelog
    assert f"\n[{RELEASE}]: {compare}/v{dated[1]}...v{RELEASE}\n" in changelog


def captured_versions(text: str) -> Iterator[str]:
    """The versions that output of the application, or a note about it, states."""
    yield from re.findall(r'"(?:app_)?version"\s*:\s*"([^"]+)"', text)
    yield from re.findall(r"cfm\.__version__\)\"\n(\S+)", text)
    yield from re.findall(r"\bversion\s+(\d+\.\d+\.\d+)", text)


def test_the_examples_print_this_release() -> None:
    stated = [
        (f"{path.parent.name}/{path.name}", version)
        for path in CHAPTERS
        for version in captured_versions(path.read_text(encoding="utf-8"))
    ]
    assert len(stated) > len(MANUALS)
    assert [entry for entry in stated if entry[1] != RELEASE] == []


def capture_date(manual: str) -> date:
    """The day on which the manual says its examples were captured."""
    words = " ".join(read(f"docs/{manual}/README.md").split())
    return date.fromisoformat(
        found(rf"captured on (\S+) against the {re.escape(RELEASE)} build", words)
    )


@pytest.mark.parametrize("manual", MANUALS)
def test_the_examples_are_not_older_than_their_capture(manual: str) -> None:
    """No example shows a time of the application from before the stated day."""
    captured = capture_date(manual)
    older = [
        (path.name, time)
        for path in CHAPTERS
        if path.parent.name == manual
        for time in re.findall(
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", path.read_text(encoding="utf-8")
        )
        if date.fromisoformat(time[:10]) < captured
    ]
    assert older == []
