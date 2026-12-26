"""SQLAlchemy ORM models for the domain core."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

from .database import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_public_id() -> str:
    return str(uuid4())


class Location(Base):
    """A node in the site → building → floor → room hierarchy."""

    __tablename__ = "locations"
    __table_args__ = (
        UniqueConstraint("parent_id", "code", name="uq_locations_parent_code"),
        # A site has no parent, and nulls are not equal, so sites need one of their own.
        Index(
            "uq_locations_site_code",
            "code",
            unique=True,
            sqlite_where=text("parent_id IS NULL"),
            postgresql_where=text("parent_id IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    code: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(255))
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    parent: Mapped[Location | None] = relationship(remote_side="Location.id")


class KeepsItsSite:
    """A record of something that happened on a site, and that stays there.

    ``site_id`` is written when the record is created and never again: an asset
    can move to another site, and the work that was done on it does not. Who may
    read and write the record follows this column.
    """

    __tablename__: str

    @declared_attr
    @classmethod
    def site_id(cls) -> Mapped[str]:
        return mapped_column(
            ForeignKey("locations.id", ondelete="RESTRICT", name=f"fk_{cls.__tablename__}_site_id"),
            index=True,
        )


class Asset(Base):
    """A piece of equipment tracked at a location.

    ``site_id`` is derived from the location hierarchy whenever the asset is
    created or moved, so the database can enforce tag uniqueness per site.
    """

    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("site_id", "tag", name="uq_assets_site_tag"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    tag: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(255))
    asset_type: Mapped[str] = mapped_column(String(128), index=True)
    criticality: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    location_id: Mapped[str] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), index=True
    )
    site_id: Mapped[str] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class MaintenanceOrder(KeepsItsSite, Base):
    """Preventive or corrective work against a single asset."""

    __tablename__ = "maintenance_orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    order_type: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    due_date: Mapped[date] = mapped_column(Date, index=True)
    completion_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Procedure(Base):
    """A versioned operating procedure (MOP, SOP, or EOP).

    Versions form a chain through ``predecessor_id``: an approved procedure is
    frozen, and a new version starts as a fresh draft linked to it. The unique
    constraint keeps the chain linear (one successor per procedure).
    """

    __tablename__ = "procedures"
    __table_args__ = (UniqueConstraint("predecessor_id", name="uq_procedures_predecessor"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    kind: Mapped[str] = mapped_column(String(8), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(255))
    steps: Mapped[list[str]] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer)
    predecessor_id: Mapped[str | None] = mapped_column(
        ForeignKey("procedures.id", ondelete="RESTRICT"), nullable=True
    )
    last_edited_by: Mapped[str] = mapped_column(String(128))
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class WorkPermit(KeepsItsSite, Base):
    """Authorization to carry out a maintenance order, optionally under a procedure."""

    __tablename__ = "work_permits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    order_id: Mapped[str] = mapped_column(
        ForeignKey("maintenance_orders.id", ondelete="RESTRICT"), index=True
    )
    procedure_id: Mapped[str | None] = mapped_column(
        ForeignKey("procedures.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    scope: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True)
    requested_by: Mapped[str] = mapped_column(String(128))
    issued_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    completion_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Incident(KeepsItsSite, Base):
    """An unplanned event observed on an asset.

    ``corrective_order_id`` links the corrective maintenance order created
    from the incident, when there is one.
    """

    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), index=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    corrective_order_id: Mapped[str | None] = mapped_column(
        ForeignKey("maintenance_orders.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class PunchItem(KeepsItsSite, Base):
    """A defect or gap found during commissioning or operations.

    A punch item is scoped to exactly one of an asset or a location; the
    service layer enforces that exactly one of the two references is set.
    ``started_by`` records who moved the item to in_progress so that closing
    can require a different verifier.
    """

    __tablename__ = "punch_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    location_id: Mapped[str | None] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    category: Mapped[str] = mapped_column(String(16), index=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    started_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    closing_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class CommissioningTest(KeepsItsSite, Base):
    """A witnessed acceptance test run on an asset before it enters service.

    Recording a result stores the executor (the request actor) and a witness
    that must be a different actor. ``punch_item_id`` links the punch item
    opened from a failed test, when there is one. Evidence entries are
    structured text notes; file evidence attaches through
    :class:`EvidenceAttachment`.
    """

    __tablename__ = "commissioning_tests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), index=True)
    procedure_id: Mapped[str | None] = mapped_column(
        ForeignKey("procedures.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(255))
    planned_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    executed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    witnessed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    punch_item_id: Mapped[str | None] = mapped_column(
        ForeignKey("punch_items.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    evidence: Mapped[list[CommissioningEvidence]] = relationship(
        order_by="CommissioningEvidence.id"
    )


class CommissioningEvidence(Base):
    """One structured text note recorded as evidence on a commissioning test.

    Rows are only ever appended while the test is pending or as part of
    recording its result; nothing updates or deletes them.
    """

    __tablename__ = "commissioning_evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    test_id: Mapped[str] = mapped_column(
        ForeignKey("commissioning_tests.id", ondelete="RESTRICT"), index=True
    )
    note: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(128))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class EvidenceObject(Base):
    """One immutable stored file, addressed by the SHA-256 of its content.

    The row is the database's view of an object in the evidence store: the
    hash, the size counted server-side while the upload streamed in, and
    the declaration made when the content first entered the store
    (filename, content type, uploader, time). Content addressing
    deduplicates — re-uploading identical bytes reuses this row, on any site.
    So the API never shows that first declaration as the object's: it shows
    the one of an attachment that the reader may read
    (:class:`EvidenceDeclaration`). Rows are append-only: nothing updates or
    deletes them, and there is no delete endpoint.
    """

    __tablename__ = "evidence_objects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(255))
    uploaded_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class EvidenceAttachment(Base):
    """One evidence object attached to one domain object — the auditable act.

    Exactly one of the four target references is set; the service enforces
    it, following the punch-item asset/location pattern. One object may be
    attached to many targets (the bytes are stored once), but only once to
    any single target — the per-target unique constraints never collide on
    rows whose target column is null, because SQL unique constraints treat
    nulls as distinct. Rows are append-only, like the audit trail.
    """

    __tablename__ = "evidence_attachments"
    __table_args__ = (
        UniqueConstraint(
            "evidence_object_id", "commissioning_test_id", name="uq_evidence_attachments_test"
        ),
        UniqueConstraint(
            "evidence_object_id", "punch_item_id", name="uq_evidence_attachments_punch_item"
        ),
        UniqueConstraint("evidence_object_id", "order_id", name="uq_evidence_attachments_order"),
        UniqueConstraint("evidence_object_id", "permit_id", name="uq_evidence_attachments_permit"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    evidence_object_id: Mapped[str] = mapped_column(
        ForeignKey("evidence_objects.id", ondelete="RESTRICT"), index=True
    )
    commissioning_test_id: Mapped[str | None] = mapped_column(
        ForeignKey("commissioning_tests.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    punch_item_id: Mapped[str | None] = mapped_column(
        ForeignKey("punch_items.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    order_id: Mapped[str | None] = mapped_column(
        ForeignKey("maintenance_orders.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    permit_id: Mapped[str | None] = mapped_column(
        ForeignKey("work_permits.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    attached_by: Mapped[str] = mapped_column(String(128))
    attached_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    evidence_object: Mapped[EvidenceObject] = relationship()
    declaration: Mapped[EvidenceDeclaration | None] = relationship(lazy="joined")
    """Written with the attachment. ``None`` if the row was inserted by hand."""


class EvidenceDeclaration(Base):
    """What the uploader of one attachment declared about its file.

    The bytes of an attachment may have been stored before, on another site and
    under another name, so what was declared is kept here and not with them.
    ``source_audit_entry_id`` is the entry that recorded the same. For the
    attachments that are older than this table, migration ``0008`` worked the
    row out, and ``origin`` says how. Rows are append-only.
    """

    __tablename__ = "evidence_declarations"
    __table_args__ = (
        CheckConstraint(
            "origin IN ('attach', 'audit_entry', 'first_ingest', 'unrecorded')",
            name="ck_evidence_declarations_origin",
        ),
        CheckConstraint(
            "(origin = 'unrecorded') = (filename IS NULL)",
            name="ck_evidence_declarations_recorded",
        ),
        CheckConstraint(
            "(filename IS NULL) = (content_type IS NULL)",
            name="ck_evidence_declarations_complete",
        ),
    )

    attachment_id: Mapped[int] = mapped_column(
        ForeignKey("evidence_attachments.id", ondelete="RESTRICT"),
        primary_key=True,
        autoincrement=False,
    )
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    origin: Mapped[str] = mapped_column(String(16))
    source_audit_entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Constraint(Base):
    """An operational constraint over a set of member assets.

    Constraints are created and retired, never edited. The
    ``mutual_exclusive_maintenance`` kind is enforced when maintenance
    orders start; the ``advisory`` kind carries free text in
    ``description`` and is only surfaced.
    """

    __tablename__ = "constraints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    members: Mapped[list[ConstraintMember]] = relationship(order_by="ConstraintMember.id")


class ConstraintMember(Base):
    """Membership of one asset in one constraint."""

    __tablename__ = "constraint_members"
    __table_args__ = (
        UniqueConstraint("constraint_id", "asset_id", name="uq_constraint_members_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    constraint_id: Mapped[str] = mapped_column(
        ForeignKey("constraints.id", ondelete="RESTRICT"), index=True
    )
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), index=True)


class User(Base):
    """A person or integration that can authenticate against the API.

    There are no passwords and no self-registration: authentication happens
    exclusively through API tokens (:class:`ApiToken`) minted by an admin.
    Users are deactivated, never deleted, so the usernames recorded in the
    audit trail keep resolving.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ApiToken(Base):
    """A bearer token that authenticates one user.

    Only the SHA-256 hash of the secret is stored; the plaintext is returned
    exactly once at creation time and cannot be recovered afterwards. Tokens
    are revoked, never deleted, and may carry an optional expiry.
    """

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    label: Mapped[str] = mapped_column(String(128))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SiteGrant(Base):
    """Where one user's write authority applies.

    The user's role says *what* they may do; their grants say *where*. A row
    with ``site_id`` set covers that site's whole subtree; a row with
    ``site_id`` null is an installation-wide grant covering every site,
    current and future. Grants scope reads as well as writes: a listing
    shows only covered rows and an uncovered object answers 404. Objects
    that belong to no single site require an installation-wide grant to
    write; who reads them is in :mod:`cfm.authz`.
    """

    __tablename__ = "site_grants"
    __table_args__ = (UniqueConstraint("user_id", "site_id", name="uq_site_grants_user_site"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_public_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    site_id: Mapped[str | None] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditEntry(Base):
    """Append-only audit trail. Rows are only ever inserted, never changed.

    Nothing in the code base updates or deletes these rows, and the API only
    exposes reads. ``scope`` records the authorization scope a domain write
    was covered by ("installation" or "site:<id>"); it is null for actions
    that carry no site-scope check, such as user and token management.
    ``resource_scope`` records what the entry concerns, in the same labels: the
    site of the record when it was written, or the installation for what belongs
    to no site. It is null in the entries that are older than the column, and a
    trigger refuses a new one without it. Read authorization uses these stored
    labels, so history is judged by the evidence written with it rather than by
    where the entity happens to sit today (see :mod:`cfm.audit_view`). Entries
    about accounts are the admin role's to read (see :mod:`cfm.authz`).
    """

    __tablename__ = "audit_entries"
    __table_args__ = (
        Index("ix_audit_entries_resource_scope_id", "resource_scope", "id"),
        Index(
            "ix_audit_entries_legacy_scope_id",
            "scope",
            "id",
            sqlite_where=text("resource_scope IS NULL"),
            postgresql_where=text("resource_scope IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True
    )
    actor: Mapped[str] = mapped_column(String(128), index=True)
    entity_type: Mapped[str] = mapped_column(String(32), index=True)
    entity_id: Mapped[str] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(32), index=True)
    scope: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_scope: Mapped[str | None] = mapped_column(String(64), nullable=True)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class SiteAttribution(Base):
    """Where the upgrade to 0.3.1 placed a record that existed before it, and why.

    Until then the site of a record was the one where its asset stood when
    somebody looked. Migration ``0006`` worked out where each one belongs from
    the audit trail and wrote one row here for each. ``method`` names the rule
    that decided, ``record_entry_id`` and ``asset_entry_id`` the audit entries it
    rests on, and ``flags`` what is worth a look. Nothing in the application
    writes this table, and nothing but a person reads it.
    """

    __tablename__ = "site_attributions"
    __table_args__ = (
        UniqueConstraint("table_name", "record_id", name="uq_site_attributions_record"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_name: Mapped[str] = mapped_column(String(32))
    record_id: Mapped[str] = mapped_column(String(36))
    site_id: Mapped[str] = mapped_column(String(36))
    method: Mapped[str] = mapped_column(String(32))
    record_entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    asset_entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    creation_site_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    flags: Mapped[list[str]] = mapped_column(JSON)
    revision: Mapped[str] = mapped_column(String(16))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


APPEND_ONLY_TABLES: Final[tuple[str, ...]] = (
    AuditEntry.__tablename__,
    CommissioningEvidence.__tablename__,
    EvidenceAttachment.__tablename__,
    EvidenceDeclaration.__tablename__,
    EvidenceObject.__tablename__,
    SiteAttribution.__tablename__,
)
"""Tables whose rows are only ever inserted, enforced at the database layer.

Migration ``0004`` installs ``BEFORE UPDATE`` / ``BEFORE DELETE`` triggers
(plus ``TRUNCATE`` on PostgreSQL) on each of these tables, and ``0005`` a
``BEFORE INSERT`` trigger on SQLite, where ``INSERT OR REPLACE`` deletes
the row it collides with. ``0006`` creates ``site_attributions`` with both,
and ``0008`` ``evidence_declarations``.
History therefore cannot be rewritten by an
application bug, a migration mistake, or an ordinary statement on a
direct connection — whatever role it uses. Triggers are not part of this
metadata, which keeps the autogenerate drift check blind to them; the
dedicated tests in ``tests/test_append_only.py`` assert their presence
and firing instead. Removing rows from one of these tables requires a
deliberate migration that drops the trigger, deletes, and recreates it —
that friction is the point.
"""
