"""The ``cfm`` command: what an administrator does outside the API.

It needs nothing but the installed package, so a host without a checkout has it
too.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from alembic.config import CommandLine

from . import __version__
from .bootstrap import BootstrapError, bootstrap_admin
from .config import get_settings
from .demo import SeedError, seed_demo
from .errors import DomainError
from .migrate import SchemaOutOfDateError, build_alembic_config

DATABASE_HELP = "SQLAlchemy database URL; defaults to CFM_DATABASE_URL or the SQLite default."


def _migrate(arguments: Sequence[str]) -> int:
    """Alembic's own command line, on the migrations inside the package."""
    # As alembic.ini has it for a checkout. Migrations say in this log what they did.
    logging.basicConfig(format="%(levelname)-5.5s [%(name)s] %(message)s")
    logging.getLogger("alembic").setLevel(logging.INFO)
    command_line = CommandLine(prog="cfm db")
    options = command_line.parser.parse_args(arguments)
    if not hasattr(options, "cmd"):
        command_line.parser.error("too few arguments")
    config = build_alembic_config(get_settings().database_url)
    config.cmd_opts = options
    command_line.run_cmd(config, options)
    return 0


def _bootstrap(options: argparse.Namespace) -> int:
    result = bootstrap_admin(
        options.username,
        options.display_name or options.username,
        label=options.token_label,
        database_url=options.database_url,
    )
    print(f"Created admin user {result.username!r} (id {result.user_id}).")
    print(f"API token (label {result.token_label!r}), shown once — store it now:")
    print(f"  {result.token}")
    return 0


def _seed_demo(options: argparse.Namespace) -> int:
    result = seed_demo(options.database_url)
    print("Seeded the demo dataset:")
    for name, value in sorted(result.counts.items()):
        print(f"  {name}: {value}")
    print("Demo API tokens, shown once — store them now:")
    for username, secret in result.tokens.items():
        print(f"  {username}: {secret}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cfm", description="Administer an installation.")
    parser.add_argument("--version", action="version", version=f"cfm {__version__}")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")
    # main() takes this one before the parser does. Here it is listed with the others.
    commands.add_parser("db", help="Migrate the database: Alembic's commands, as 'upgrade head'.")

    bootstrap = commands.add_parser(
        "bootstrap", help="Create the first admin user and print its API token once."
    )
    bootstrap.set_defaults(run=_bootstrap)
    bootstrap.add_argument("username", help="Admin username (lowercase slug).")
    bootstrap.add_argument("--display-name", help="Human-readable name; defaults to the username.")
    bootstrap.add_argument(
        "--token-label",
        default="bootstrap",
        help="Label for the minted API token (default: bootstrap).",
    )
    bootstrap.add_argument("--database-url", help=DATABASE_HELP)

    demo = commands.add_parser("seed-demo", help="Fill an empty database with a synthetic campus.")
    demo.set_defaults(run=_seed_demo)
    demo.add_argument("--database-url", help=DATABASE_HELP)
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code."""
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments and arguments[0] == "db":
        return _migrate(arguments[1:])
    options = _parser().parse_args(arguments)
    try:
        code: int = options.run(options)
    except (BootstrapError, DomainError, SchemaOutOfDateError, SeedError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return code
