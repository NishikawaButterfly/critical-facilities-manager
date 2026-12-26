"""Recording helpers for the append-only audit trail."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from .models import AuditEntry, utc_now
from .scopes import ACCOUNT_ENTITY_TYPES, ADMISSIONS, scope_label


def jsonable(value: Any) -> Any:
    """Convert a value into something the JSON audit columns can store."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def _authority(session: Session, entity_type: str, site_id: str | None) -> str | None:
    """The label of the grant that covered a write on this site.

    ``None`` where no grant is asked for: accounts follow the role, and a script
    has no request. In a request, a write that no check admitted is a route that
    forgot to ask. It fails, so that the write is rolled back.
    """
    admissions: dict[str | None, str] | None = session.info.get(ADMISSIONS)
    if admissions is None or entity_type in ACCOUNT_ENTITY_TYPES:
        return None
    authority = admissions.get(site_id, admissions.get(None))
    if authority is None:
        raise RuntimeError(
            f"no check admitted a write on {scope_label(site_id)}, which this {entity_type} "
            "belongs to; the route has to ask for the grant before it writes"
        )
    return authority


def record_audit(
    session: Session,
    *,
    actor: str,
    entity_type: str,
    entity_id: str,
    action: str,
    site_id: str | None,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    occurred_at: datetime | None = None,
) -> AuditEntry:
    """Append one audit entry. The caller owns the transaction.

    ``site_id`` is the site that the entry concerns: where the record belongs at
    the time of the write. It is ``None`` for what belongs to no site.
    """
    entry = AuditEntry(
        occurred_at=occurred_at or utc_now(),
        actor=actor,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        scope=_authority(session, entity_type, site_id),
        resource_scope=scope_label(site_id),
        before=before,
        after=after,
    )
    session.add(entry)
    return entry
