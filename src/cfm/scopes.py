"""The labels that audit entries and grants name a site, or all of them, by."""

from __future__ import annotations

from typing import Final

INSTALLATION_SCOPE: Final = "installation"
"""The label of an installation-wide grant, and of what belongs to no site."""

ACCOUNT_ENTITY_TYPES: Final = ("api_token", "site_grant", "user")
"""The audit entries that say who has an account, and which tokens and grants."""

ADMISSIONS: Final = "cfm.admissions"
"""Where a session keeps what the checks of its request have admitted.

It maps each site, or ``None`` for the whole installation, to the label of the
grant that covered it. :func:`cfm.database.get_session` starts it empty, the
checks of :class:`cfm.authz.SiteAccess` fill it in and
:func:`cfm.audit.record_audit` reads it. A session has none outside a request,
as in the seed and bootstrap scripts.
"""


def site_scope(site_id: str) -> str:
    """The label of one site."""
    return f"site:{site_id}"


def scope_label(site_id: str | None) -> str:
    """The label of a site, or of the installation if there is none."""
    return INSTALLATION_SCOPE if site_id is None else site_scope(site_id)
