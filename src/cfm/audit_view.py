"""What a reader limited to some sites sees of the audit trail.

An entry is shown to the readers of the site it concerns, whichever grant
covered the write. Release 0.3.0 and older recorded that grant and not the site.
Nothing works the site out afterwards: those entries keep the rule they were
written under, by the grant. One kind of them holds two sites by itself, the
move of an asset from one to another. Each side is shown its own half of it.

What is withheld is left out of the answer and named there. The stored row
never changes, and an installation-wide reader sees it as it is.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, and_, or_

from .models import AuditEntry
from .scopes import INSTALLATION_SCOPE, site_scope

DEDUPLICATION_FLAG = "content_already_stored"
"""In the entry of an attachment: whether the store held these bytes already.

Releases up to 0.3.0 recorded it. The bytes may have come from another site, so
a site's readers are not told, and new entries do not say it.
"""


def _is_old_move() -> ColumnElement[bool]:
    """Entries of moves between two sites, from before both sides had their own."""
    return and_(
        AuditEntry.resource_scope.is_(None),
        AuditEntry.entity_type == "asset",
        AuditEntry.action == "updated",
        AuditEntry.after["site_id"].as_string().is_not(None),
    )


def entries_of(sites: Sequence[str]) -> ColumnElement[bool]:
    """The entries that concern one of these sites, for the readers of those alone.

    ``ix_audit_entries_resource_scope_id`` serves the first and the last branch
    and ``ix_audit_entries_legacy_scope_id`` the one in between.
    """
    labels = [site_scope(site) for site in sites]
    return or_(
        AuditEntry.resource_scope.in_(labels),
        and_(
            AuditEntry.resource_scope.is_(None),
            AuditEntry.scope.in_(labels),
        ),
        and_(
            _is_old_move(),
            or_(
                AuditEntry.before["site_id"].as_string().in_(sites),
                AuditEntry.after["site_id"].as_string().in_(sites),
            ),
        ),
    )


@dataclass(frozen=True)
class AuditView:
    """The parts of an entry that can differ between readers."""

    scope: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    withheld: list[str]


def view_of(entry: AuditEntry, sites: Sequence[str] | None) -> AuditView:
    """The entry as a reader of these sites sees it, or of all of them for ``None``."""
    scope, before, after = entry.scope, entry.before, entry.after
    withheld: list[str] = []
    if sites is None:
        return AuditView(scope, before, after, withheld)
    # The same test as _is_old_move(), on the row that it let through.
    if (
        entry.resource_scope is None
        and (entry.entity_type, entry.action) == ("asset", "updated")
        and after is not None
        and after.get("site_id") is not None
    ):
        if (before or {}).get("site_id") not in sites:
            before = None
            withheld.append("before")
        if after["site_id"] not in sites:
            after = None
            withheld.append("after")
        if scope not in (None, INSTALLATION_SCOPE, *map(site_scope, sites)):
            scope = None
            withheld.append("scope")
    if entry.action == "evidence_attached" and after is not None and DEDUPLICATION_FLAG in after:
        after = {key: value for key, value in after.items() if key != DEDUPLICATION_FLAG}
        withheld.append(f"after.{DEDUPLICATION_FLAG}")
    return AuditView(scope, before, after, withheld)
