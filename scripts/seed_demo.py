"""Seed a small synthetic demo site into the configured database.

The same as ``cfm seed-demo``, which an installed package has too:
    python scripts/seed_demo.py [--database-url URL]
"""

from __future__ import annotations

import sys

from cfm.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["seed-demo", *sys.argv[1:]]))
