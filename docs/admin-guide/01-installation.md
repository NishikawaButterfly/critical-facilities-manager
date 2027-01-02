# 1. Installation

[Guide index](README.md) · [Next: Configuration →](02-configuration.md)

## What you need

- **Python 3.12 or newer.** The package declares `requires-python = ">=3.12"`.
  CI builds and tests on 3.12 and 3.13; this guide was verified on CPython
  3.13.3.
- **A checkout of the repository, or the source archive of a
  [release](../releases.md).** Not just the package — see
  [what the package ships](#what-the-package-ships) below.
- **A writable directory for the evidence store** and, if you use SQLite, for
  the database file.

Nothing else. There is no message broker, no cache, no background worker, and
no separate frontend build. The application is one process.

## Installing from a checkout

```
$ git clone https://github.com/NishikawaButterfly/critical-facilities-manager.git
$ cd critical-facilities-manager
$ python -m venv .venv
# Activate .venv with the command for your shell, then:
$ python -m pip install -e .
```

`pip install -e .` installs the runtime dependencies only: FastAPI, Starlette,
uvicorn, SQLAlchemy, Alembic, psycopg, pydantic, pydantic-settings, and
python-multipart. Add the `dev` extra (`pip install -e ".[dev]"`) if you also
want to run the test suite on the deployment host; it pulls in pytest, mypy,
ruff, and httpx, none of which the application needs at runtime.

It takes the newest version of each package that `pyproject.toml` allows. To get
the versions that CI tests, which `uv.lock` pins with their hashes, use
[uv](https://docs.astral.sh/uv/) instead: `uv sync --locked` makes `.venv` and
installs them into it. The [files of a release](../releases.md#install-a-release)
have the same versions, for an installation with `pip`.

The PostgreSQL driver is a hard dependency, not an extra: `psycopg[binary]`
installs whether or not you use PostgreSQL. That means a SQLite deployment
carries a driver it never loads, and a PostgreSQL deployment needs no extra
install step.

### Confirming the install

```
$ python -c "import cfm; print(cfm.__version__)"
0.3.2
$ python -m uvicorn cfm.main:app --port 8000
```

The second command will refuse to start until the database exists and is
migrated — that refusal is the correct first result, and
[Migrations](04-migrations.md) explains it. If instead you get a
`ValidationError` naming a setting, your configuration is wrong; see
[Configuration](02-configuration.md).

## What the package ships

Building and installing the wheel (`pip install .`) puts this into
`site-packages/cfm`, verified by listing the installed directory:

- Every application module: `main.py`, `config.py`, `database.py`,
  `migrate.py`, `evidence.py`, `ratelimit.py`, `bodylimit.py`, `bootstrap.py`,
  `demo.py`, the `api/` routers, and the `services/` layer.
- **The migration chain**: `migrations/env.py`, the
  `migrations/transaction.py` it imports, `migrations/script.py.mako`,
  `migrations/versions/0001_baseline.py` through
  `0009_site_codes.py`, and the `migrations/support/` modules that
  `0006` and `0008` import.
- **The web frontend**: `web/index.html`, `web/app.css`, `web/app.js`,
  `web/api.js`, `web/dom.js`, `web/i18n.js`, `web/order-actions.json`,
  `web/permit-actions.json`, `web/views/{tree,board,audit}.js`, and the
  sentences of the page in each of its languages, `web/locales/<code>.json`.
  There is no build step; the files in the tree are the files served.
- `py.typed`, so type checkers see the annotations.

Installing it also puts the command **`cfm`** next to the interpreter:

| Command | What it does |
|---------|--------------|
| `cfm db …` | Migrates the database: Alembic's commands, as `cfm db upgrade head` ([Migrations](04-migrations.md)) |
| `cfm bootstrap` | Creates the first administrator ([First run and bootstrap](05-first-run-and-bootstrap.md)) |
| `cfm seed-demo` | Fills an empty database with the demo campus ([the same chapter](05-first-run-and-bootstrap.md#seeding-the-demo-dataset)) |
| `cfm check-evidence` | Compares what the database records with the files in the evidence directory ([Evidence storage](07-evidence-storage.md#comparing-the-store-with-the-database)) |
| `cfm --version` | Prints the version |

`python -m cfm` is the same command, for when `cfm` is not on the `PATH`.

So **the wheel is enough to run an installation.** CI installs it in an environment
with nothing else, migrates a database, creates the first administrator, and starts
the application, all without a checkout. What it does not have:

| Not packaged | What for |
|--------------|----------|
| `scripts/preflight_upgrade_0_3_1.py` | Looking at a database before the [upgrade to 0.3.1](13-upgrades.md#upgrading-to-031) |
| `alembic.ini` | The `alembic` command. `cfm db` does the same without it |
| `.env.example`, `docs/` | A configuration to start from, and this guide |
| `tests/` | The test suite |

The source archive of a release has all of these. `scripts/bootstrap_admin.py` and
`scripts/seed_demo.py`, which earlier versions of this guide used, are still in it.
They run `cfm bootstrap` and `cfm seed-demo`.

## What the project does not provide

Verified by listing every tracked file: there is no `Dockerfile`, no compose
file, no systemd unit, no nginx configuration, and no installer. Packaging the
service for your platform, supervising the process, and terminating TLS are
yours to arrange — see [Running behind a reverse proxy](09-reverse-proxy.md).

## Where things live at runtime

Two paths matter, and both default to values **relative to the process's
working directory**:

| Path | Default | Set with |
|------|---------|----------|
| Database | `./cfm.db` (SQLite) | `CFM_DATABASE_URL` |
| Evidence store | `./evidence` | `CFM_EVIDENCE_DIR` |

Relative defaults mean that starting the service from a different directory
silently points it at a different database and a different evidence store.
Verified: the same `./evidence` setting resolved to two different absolute
roots when the process was started from two different directories. **Set both
to absolute paths in any real deployment.**

---

[Guide index](README.md) · [Next: Configuration →](02-configuration.md)
