"""The ``cfm`` command, run as a program of its own and away from the checkout."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from cfm import __version__

ROOT = Path(__file__).resolve().parents[1]


def _run(directory: Path, *command: str) -> subprocess.CompletedProcess[str]:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("CFM_")}
    database = f"sqlite:///{(directory / 'cfm.db').as_posix()}"
    return subprocess.run(  # noqa: S603 - this interpreter and fixed commands
        [sys.executable, *command],
        cwd=directory,
        env=kept | {"CFM_DATABASE_URL": database, "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _cfm(directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return _run(directory, "-m", "cfm", *arguments)


def test_an_installation_is_set_up_without_the_checkout(tmp_path: Path) -> None:
    migrated = _cfm(tmp_path, "db", "upgrade", "head")
    assert migrated.returncode == 0, migrated.stderr
    assert "INFO  [alembic.runtime.migration] Running upgrade 0008 -> 0009" in migrated.stderr
    assert "0009 (head)" in _cfm(tmp_path, "db", "current").stdout

    created = _cfm(tmp_path, "bootstrap", "rowan-admin", "--display-name", "Rowan Ellis")
    assert created.returncode == 0, created.stderr
    lines = created.stdout.splitlines()
    assert lines[0].startswith("Created admin user 'rowan-admin' (id ")
    assert lines[1] == "API token (label 'bootstrap'), shown once — store it now:"
    assert len(lines[2].strip()) == 43

    script = str(ROOT / "scripts" / "bootstrap_admin.py")
    again = [_cfm(tmp_path, "bootstrap", "second-admin"), _run(tmp_path, script, "second-admin")]
    for refused in again:
        assert refused.returncode == 1
        assert refused.stderr.startswith("error: The database already contains users;")
        assert refused.stdout == ""


def test_the_demo_is_seeded_without_the_checkout(tmp_path: Path) -> None:
    seeded = _cfm(tmp_path, "seed-demo")
    assert seeded.returncode == 0, seeded.stderr
    assert seeded.stdout.startswith("Seeded the demo dataset:\n  api_tokens: 4\n")
    assert "  rowan-admin: " in seeded.stdout


def test_a_database_without_a_revision_is_reported_in_one_line(tmp_path: Path) -> None:
    assert _cfm(tmp_path, "db", "upgrade", "head").returncode == 0
    assert _cfm(tmp_path, "db", "stamp", "base").returncode == 0
    refused = _cfm(tmp_path, "bootstrap", "rowan-admin")
    assert refused.returncode == 1
    assert refused.stderr.count("\n") == 1
    assert "has tables but no Alembic revision stamp" in refused.stderr
    assert "'cfm db stamp 0001'" in refused.stderr


@pytest.mark.parametrize(
    ("arguments", "code", "told"),
    [
        (["--version"], 0, f"cfm {__version__}"),
        (["--help"], 0, "bootstrap"),
        (["db", "--help"], 0, "usage: cfm db"),
        ([], 2, "usage: cfm"),
        (["db"], 2, "usage: cfm db"),
        (["upgrade"], 2, "invalid choice: 'upgrade'"),
        (["db", "upgrade", "9999"], 255, "Can't locate revision identified by '9999'"),
    ],
)
def test_the_command_line_answers(
    tmp_path: Path, arguments: list[str], code: int, told: str
) -> None:
    answer = _cfm(tmp_path, *arguments)
    # Windows keeps the whole number of an exit code, and POSIX its last byte.
    assert answer.returncode & 255 == code
    assert told in answer.stdout + answer.stderr


def test_the_package_installs_the_command() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    command = EntryPoint(name="cfm", value=project["scripts"]["cfm"], group="console_scripts")
    assert callable(command.load())
