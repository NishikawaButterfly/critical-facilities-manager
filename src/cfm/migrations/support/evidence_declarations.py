"""What the uploader of each attachment made before revision ``0008`` declared.

Until then the filename and the content type of a file were kept once for its
bytes, as the first uploader declared them, and an attachment had none of its
own. What each later uploader declared is in the audit entry of the attachment.
This module works it out for the attachments that already exist. The migration
writes the answer, and ``scripts/preflight_upgrade_0_3_1.py`` shows it
beforehand.

The rules, in the order they are tried:

1. The audit entry that names the attachment, on the same record and with the
   same object (``audit_entry``).
2. Without one, the object's own row, if this attachment came with it
   (``first_ingest``): it is the earliest one of the object, by the same
   person, and at most a minute younger. One request wrote both.
3. Otherwise nothing, and the attachment says so (``unrecorded``). The object's
   row is then somebody else's declaration, which may come from another site.

An attachment that audit entries name, but none that fits it, is reported and
not guessed at. An entry that does not fit is passed over where another one
does, because SQLite gives the highest number out again once its row is gone.

The result depends on nothing but the tables, and nothing here writes.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Final

import sqlalchemy as sa

_TARGETS: Final[dict[str, str]] = {
    "commissioning_test_id": "commissioning_test",
    "punch_item_id": "punch_item",
    "order_id": "maintenance_order",
    "permit_id": "work_permit",
}
"""The columns that name the record of an attachment, and its name in the trail."""

_WITH_THE_OBJECT: Final = timedelta(seconds=60)
"""How long after its object the first attachment can be: the same request wrote them."""

_LONGEST: Final = 255
"""The length of both columns, which the application cuts a declaration to."""

_objects = sa.table(
    "evidence_objects",
    sa.column("id"),
    sa.column("sha256"),
    sa.column("filename"),
    sa.column("content_type"),
    sa.column("uploaded_by"),
    sa.column("created_at", sa.DateTime(timezone=True)),
)
_attachments = sa.table(
    "evidence_attachments",
    sa.column("id"),
    sa.column("evidence_object_id"),
    *(sa.column(name) for name in _TARGETS),
    sa.column("attached_by"),
    sa.column("attached_at", sa.DateTime(timezone=True)),
)
_entries = sa.table(
    "audit_entries",
    sa.column("id"),
    sa.column("entity_type"),
    sa.column("entity_id"),
    sa.column("action"),
    sa.column("after", sa.JSON()),
)


@dataclass(frozen=True)
class Declaration:
    """What one attachment says about its file, and where that comes from."""

    attachment_id: int
    origin: str
    filename: str | None = None
    content_type: str | None = None
    source_audit_entry_id: int | None = None


@dataclass
class Result:
    declarations: list[Declaration] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    """The attachments whose audit entry says something else than the attachment."""

    def counts(self) -> Counter[str]:
        return Counter(declaration.origin for declaration in self.declarations)


def _entries_by_attachment(connection: sa.Connection) -> dict[int, list[Any]]:
    """The entries of attachments, in the order they were written, by the number they name."""
    query = (
        sa.select(_entries).where(_entries.c.action == "evidence_attached").order_by(_entries.c.id)
    )
    found: dict[int, list[Any]] = {}
    for entry in connection.execute(query):
        number = entry.after.get("attachment_id") if isinstance(entry.after, dict) else None
        if isinstance(number, int):
            found.setdefault(number, []).append(entry)
    return found


def _declares(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _LONGEST


def _fits(entry: Any, attachment: Any) -> bool:
    """Whether the entry is about this attachment and holds what was declared."""
    on_the_same_record = any(
        entry.entity_type == entity_type and entry.entity_id == getattr(attachment, column)
        for column, entity_type in _TARGETS.items()
    )
    return bool(
        on_the_same_record
        and entry.after.get("evidence_object_id") == attachment.evidence_object_id
        and entry.after.get("sha256") == attachment.sha256
        and _declares(entry.after.get("filename"))
        and _declares(entry.after.get("content_type"))
    )


def _came_with_the_object(attachment: Any) -> bool:
    age = attachment.attached_at - attachment.created_at
    return bool(attachment.attached_by == attachment.uploaded_by and abs(age) <= _WITH_THE_OBJECT)


def declare_attachments(connection: sa.Connection) -> Result:
    """A declaration for every attachment, or the reason why there is none."""
    result = Result()
    if not sa.inspect(connection).has_table("evidence_attachments"):
        # Release 0.2.0 had no files.
        return result
    named = _entries_by_attachment(connection)
    query = (
        sa.select(
            _attachments,
            _objects.c.sha256,
            _objects.c.filename,
            _objects.c.content_type,
            _objects.c.uploaded_by,
            _objects.c.created_at,
        )
        .join_from(
            _attachments, _objects, _objects.c.id == _attachments.c.evidence_object_id, isouter=True
        )
        .order_by(_attachments.c.id)
    )
    seen: set[str] = set()
    for attachment in connection.execute(query):
        is_earliest = attachment.evidence_object_id not in seen
        seen.add(attachment.evidence_object_id)
        entries = named.get(attachment.id, [])
        own = next((entry for entry in reversed(entries) if _fits(entry, attachment)), None)
        if own is not None:
            declaration = Declaration(
                attachment.id,
                "audit_entry",
                own.after["filename"],
                own.after["content_type"],
                own.id,
            )
        elif entries:
            result.refused.append(
                f"evidence_attachments {attachment.id}: audit entry "
                f"{', '.join(str(entry.id) for entry in entries)} names it and does not match "
                "its record, its object or the form of a declaration"
            )
            continue
        elif is_earliest and attachment.sha256 is not None and _came_with_the_object(attachment):
            declaration = Declaration(
                attachment.id, "first_ingest", attachment.filename, attachment.content_type
            )
        else:
            declaration = Declaration(attachment.id, "unrecorded")
        result.declarations.append(declaration)
    return result
