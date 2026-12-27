"""Create the first admin user and print its API token once.

The same as ``cfm bootstrap``, which an installed package has too:
    python scripts/bootstrap_admin.py USERNAME [--display-name NAME]
        [--token-label LABEL] [--database-url URL]
"""

from __future__ import annotations

import sys

from cfm.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["bootstrap", *sys.argv[1:]]))
