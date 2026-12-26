"""Where each record made before revision ``0006`` belongs.

Until then an order, a permit, an incident, a commissioning test or a punch
item had no site of its own. Whoever could read its asset could read it, so an
asset that moved took its whole history along. From ``0006`` on, every record
keeps a site. This module works out which one for the records that already
exist, from the audit trail. The migration writes the answer, and
``scripts/preflight_upgrade_0_3_1.py`` shows it beforehand.

The rules, in the order they are tried:

1. A punch item raised on a location belongs to the site at the root of it.
2. Unfinished work goes where its asset is, because it still has to be
   finished there.
3. Finished work belongs to the site that wrote on it last. An entry admitted
   by a grant on one site names that site (``site:<id>``). For any other entry
   it is the site where the asset stood when it was written, which the entries
   of the asset tell.
4. Where the trail does not tell, or the site it names has been deleted, the
   record stays with its asset, as it was before.

So a site that gets a record had its asset when the record was last written,
or has it now, or had the location that the record was raised on.

The result depends on nothing but the tables, and nothing here writes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Final

import sqlalchemy as sa

ENTITY_TYPES: Final[dict[str, str]] = {
    "maintenance_orders": "maintenance_order",
    "work_permits": "work_permit",
    "incidents": "incident",
    "commissioning_tests": "commissioning_test",
    "punch_items": "punch_item",
}
"""The tables whose rows get a site, and the name each has in the audit trail."""

_UNFINISHED: Final[dict[str, frozenset[str]]] = {
    "maintenance_orders": frozenset({"draft", "scheduled", "in_progress"}),
    "incidents": frozenset({"open", "investigating"}),
    "commissioning_tests": frozenset({"pending"}),
    "punch_items": frozenset({"open", "in_progress"}),
}
"""The statuses that leave something to do. A permit also depends on its order."""

_SITE_SCOPE: Final = "site:"

_NEAR: Final = timedelta(seconds=60)
"""PostgreSQL gives an entry its id before the write commits, so of a write and
a move that ran at the same time the ids do not say which came first."""

_locations = sa.table("locations", sa.column("id"), sa.column("kind"), sa.column("parent_id"))
_assets = sa.table("assets", sa.column("id"), sa.column("site_id"))
_orders = sa.table(
    "maintenance_orders", sa.column("id"), sa.column("status"), sa.column("asset_id")
)
_permits = sa.table("work_permits", sa.column("id"), sa.column("status"), sa.column("order_id"))
_incidents = sa.table(
    "incidents",
    sa.column("id"),
    sa.column("status"),
    sa.column("asset_id"),
    sa.column("corrective_order_id"),
)
_tests = sa.table(
    "commissioning_tests",
    sa.column("id"),
    sa.column("status"),
    sa.column("asset_id"),
    sa.column("punch_item_id"),
)
_punch_items = sa.table(
    "punch_items",
    sa.column("id"),
    sa.column("status"),
    sa.column("asset_id"),
    sa.column("location_id"),
)
_audit = sa.table(
    "audit_entries",
    sa.column("id"),
    sa.column("occurred_at", sa.DateTime(timezone=True)),
    sa.column("entity_type"),
    sa.column("entity_id"),
    sa.column("action"),
    sa.column("scope"),
    sa.column("before", sa.JSON()),
    sa.column("after", sa.JSON()),
)


@dataclass(frozen=True)
class Placement:
    """The site one record gets, the rule that chose it and what it rests on."""

    table: str
    record_id: str
    site_id: str
    method: str
    record_entry_id: int | None = None
    asset_entry_id: int | None = None
    creation_site_id: str | None = None
    flags: tuple[str, ...] = ()
    site_before: str | None = None
    """The site that read the record until now, if any did."""


@dataclass(frozen=True)
class Result:
    """Every record's placement, and what is in the way of the upgrade."""

    placements: list[Placement]
    refused: list[str]
    """The records that no rule can place. The upgrade does not start with any."""
    split: list[str]
    """Pairs of linked records that end up on two sites."""

    def counts(self) -> Counter[tuple[str, str]]:
        """How many records of each table each rule placed."""
        return Counter((placement.table, placement.method) for placement in self.placements)

    def flagged(self) -> dict[str, list[Placement]]:
        """The placements worth a look, by the reason."""
        found: dict[str, list[Placement]] = {}
        for placement in self.placements:
            for flag in placement.flags:
                found.setdefault(flag, []).append(placement)
        return found


@dataclass(frozen=True)
class _Entry:
    id: int
    occurred_at: datetime
    scope: str | None


@dataclass(frozen=True)
class _Stay:
    """An asset on one site, since the entry that put it there."""

    entry_id: int
    since: datetime
    site_id: str


@dataclass
class _Asset:
    """Where an asset is, and where its entries say that it has been.

    ``stays`` is empty unless the entries tell the whole way: a first one that
    created the asset, moves that each start where the one before ended, and an
    end where the asset is now.
    """

    site_id: str
    stays: list[_Stay] = field(default_factory=list)

    def at(self, entry_id: int) -> _Stay | None:
        """Where the asset was when an entry was written."""
        until_then = [stay for stay in self.stays if stay.entry_id < entry_id]
        return until_then[-1] if until_then else None

    def moved_about(self, moment: datetime) -> bool:
        return any(abs(stay.since - moment) <= _NEAR for stay in self.stays[1:])


@dataclass
class _Trail:
    """The first and the last entry of one record."""

    created: _Entry | None = None
    last: _Entry | None = None


def _payload(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _read_assets(connection: sa.Connection) -> dict[str, _Asset]:
    assets = {row.id: _Asset(row.site_id) for row in connection.execute(sa.select(_assets))}
    broken: set[str] = set()
    query = (
        sa.select(_audit)
        .where(_audit.c.entity_type == "asset", _audit.c.action.in_(("created", "updated")))
        .order_by(_audit.c.id)
    )
    for entry in connection.execute(query):
        asset = assets.get(entry.entity_id)
        after = _payload(entry.after)
        if asset is None or "site_id" not in after:
            continue
        came_from = asset.stays[-1].site_id if asset.stays else None
        if _payload(entry.before).get("site_id") != came_from or (
            (entry.action == "created") is bool(asset.stays)
        ):
            broken.add(entry.entity_id)
        asset.stays.append(_Stay(entry.id, entry.occurred_at, after["site_id"]))
    for asset_id, asset in assets.items():
        if asset_id in broken or (asset.stays and asset.stays[-1].site_id != asset.site_id):
            asset.stays.clear()
    return assets


def _read_trails(connection: sa.Connection) -> dict[tuple[str, str], _Trail]:
    trails: dict[tuple[str, str], _Trail] = {}
    query = (
        sa.select(
            _audit.c.id,
            _audit.c.occurred_at,
            _audit.c.entity_type,
            _audit.c.entity_id,
            _audit.c.action,
            _audit.c.scope,
        )
        .where(_audit.c.entity_type.in_(ENTITY_TYPES.values()))
        .order_by(_audit.c.id)
    )
    for row in connection.execute(query):
        trail = trails.setdefault((row.entity_type, row.entity_id), _Trail())
        trail.last = _Entry(row.id, row.occurred_at, row.scope)
        if row.action == "created":
            trail.created = trail.last
    return trails


class _Locations:
    """The location tree, with the trail to stand in for rows that are gone.

    SQLite let 0.3.0 delete a location that a punch item was raised on.
    """

    def __init__(self, connection: sa.Connection) -> None:
        self.rows: dict[str, tuple[str, str | None]] = {
            row.id: (row.kind, row.parent_id) for row in connection.execute(sa.select(_locations))
        }
        self._connection = connection
        self._gone: dict[str, tuple[str, str | None]] | None = None

    def is_site(self, location_id: str) -> bool:
        kind, parent_id = self.rows.get(location_id, ("", None))
        return kind == "site" and parent_id is None

    def root_of(self, location_id: str) -> str | None:
        """The site above a location, or ``None`` if neither rows nor trail lead to one."""
        seen: set[str] = set()
        while location_id not in seen:
            seen.add(location_id)
            known = self.rows.get(location_id) or self._from_trail().get(location_id)
            if known is None:
                return None
            kind, parent_id = known
            if parent_id is None:
                return location_id if kind == "site" else None
            location_id = parent_id
        return None

    def _from_trail(self) -> dict[str, tuple[str, str | None]]:
        if self._gone is None:
            query = sa.select(_audit.c.entity_id, _audit.c.before, _audit.c.after).where(
                _audit.c.entity_type == "location", _audit.c.action.in_(("created", "deleted"))
            )
            self._gone = {}
            for entry in self._connection.execute(query):
                snapshot = _payload(entry.after) or _payload(entry.before)
                if "kind" in snapshot:
                    self._gone[entry.entity_id] = (snapshot["kind"], snapshot.get("parent_id"))
        return self._gone


def _site_named_by(entry: _Entry | None) -> str | None:
    """The site whose grant admitted a write, if one did and not a wider one."""
    if entry is None or entry.scope is None or not entry.scope.startswith(_SITE_SCOPE):
        return None
    return entry.scope.removeprefix(_SITE_SCOPE)


@dataclass(frozen=True)
class _Record:
    """A row to place, and the record it points to, if any."""

    table: str
    id: str
    asset_id: str | None
    unfinished: bool
    location_id: str | None = None
    linked_to: tuple[str, str | None] | None = None


def _read_records(connection: sa.Connection) -> Iterator[_Record]:
    orders: dict[str, tuple[str | None, str]] = {}
    unfinished_order = _UNFINISHED["maintenance_orders"]
    for row in connection.execute(sa.select(_orders)):
        orders[row.id] = (row.asset_id, row.status)
        yield _Record("maintenance_orders", row.id, row.asset_id, row.status in unfinished_order)
    for row in connection.execute(sa.select(_permits)):
        asset_id, order_status = orders.get(row.order_id, (None, ""))
        # A permit still requested for a finished order is not open work.
        unfinished = row.status == "issued" or (
            row.status == "requested" and order_status in unfinished_order
        )
        yield _Record(
            "work_permits",
            row.id,
            asset_id,
            unfinished,
            linked_to=("maintenance_orders", row.order_id),
        )
    for row in connection.execute(sa.select(_incidents)):
        yield _Record(
            "incidents",
            row.id,
            row.asset_id,
            row.status in _UNFINISHED["incidents"],
            linked_to=("maintenance_orders", row.corrective_order_id),
        )
    for row in connection.execute(sa.select(_tests)):
        yield _Record(
            "commissioning_tests",
            row.id,
            row.asset_id,
            row.status in _UNFINISHED["commissioning_tests"],
            linked_to=("punch_items", row.punch_item_id),
        )
    for row in connection.execute(sa.select(_punch_items)):
        yield _Record(
            "punch_items",
            row.id,
            row.asset_id,
            row.status in _UNFINISHED["punch_items"],
            location_id=row.location_id,
        )


def _place_on_asset(
    record: _Record, asset: _Asset, trail: _Trail, locations: _Locations
) -> Placement | None:
    """Rules 2, 3 and 4. ``None`` if the asset itself is on nothing that is a site."""
    if not locations.is_site(asset.site_id):
        return None
    created = _site_named_by(trail.created)
    if created is None and trail.created is not None:
        first = asset.at(trail.created.id)
        created = first.site_id if first is not None else None
    last = trail.last
    here = Placement(
        record.table,
        record.id,
        asset.site_id,
        "status_quo",
        record_entry_id=last.id if last is not None else None,
        creation_site_id=created,
        site_before=asset.site_id,
    )

    flags: list[str] = []
    if record.unfinished:
        arrived = asset.stays[-1].entry_id if asset.stays else None
        placed = replace(here, method="open_work", asset_entry_id=arrived)
    elif last is None:
        placed = here
        flags.append("history_unrecorded")
    elif (named := _site_named_by(last)) is not None:
        placed = replace(here, site_id=named, method="last_write_authority")
        stay = asset.at(last.id)
        if stay is not None and stay.site_id != named:
            flags.append("timeline_disagrees")
    elif (stay := asset.at(last.id)) is not None:
        placed = replace(
            here, site_id=stay.site_id, method="last_write_timeline", asset_entry_id=stay.entry_id
        )
        if asset.moved_about(last.occurred_at):
            flags.append("near_transfer")
    else:
        placed = here
        flags.append("timeline_unverified")

    if not locations.is_site(placed.site_id):
        # A site can be deleted once its assets have left. Nobody holds a grant
        # on it any more, and PostgreSQL could not refer to it.
        placed = here
        flags = ["site_deleted"]
    if created is not None and created != placed.site_id:
        flags.append("spans_transfer")
    return replace(placed, flags=tuple(flags))


def _place_on_location(
    record: _Record, location_id: str, trail: _Trail, locations: _Locations
) -> Placement | None:
    """Rule 1. ``None`` if nothing says where the location was."""
    root = locations.root_of(location_id)
    if root is None:
        return None
    flags = []
    if location_id not in locations.rows:
        flags.append("location_deleted")
    if root not in locations.rows:
        # Only on SQLite, which does not hold the reference. As before, only
        # a grant on every site reaches the item.
        flags.append("site_deleted")
    return Placement(
        record.table,
        record.id,
        root,
        "location_tree_from_trail" if flags else "location_tree",
        record_entry_id=trail.last.id if trail.last is not None else None,
        creation_site_id=root,
        flags=tuple(flags),
        site_before=None if flags else root,
    )


def _split_links(records: Iterable[_Record], placements: Iterable[Placement]) -> list[str]:
    sites = {(placement.table, placement.record_id): placement.site_id for placement in placements}
    split = []
    for record in records:
        if record.linked_to is None:
            continue
        other_table, other_id = record.linked_to
        site = sites.get((record.table, record.id))
        other_site = sites.get((other_table, other_id or ""))
        if site is not None and other_site is not None and site != other_site:
            split.append(f"{record.table} {record.id} and {other_table} {other_id}")
    return split


def place_records(connection: sa.Connection) -> Result:
    """Work out the site of every record. Reads only."""
    locations = _Locations(connection)
    assets = _read_assets(connection)
    trails = _read_trails(connection)
    records = list(_read_records(connection))
    placements: list[Placement] = []
    refused: list[str] = []
    for record in records:
        trail = trails.get((ENTITY_TYPES[record.table], record.id), _Trail())
        if record.location_id is not None:
            placed = _place_on_location(record, record.location_id, trail, locations)
            problem = f"nothing says which site location {record.location_id} was on"
        else:
            asset = assets.get(record.asset_id or "")
            placed = _place_on_asset(record, asset, trail, locations) if asset else None
            problem = f"asset {record.asset_id} is not there, or not on a site"
        if placed is None:
            refused.append(f"{record.table} {record.id}: {problem}")
        else:
            placements.append(placed)
    return Result(placements, refused, _split_links(records, placements))
