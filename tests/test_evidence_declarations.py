"""What each attachment says about its file, where two sites hold the same bytes.

The bytes are stored once for the whole installation. The filename and the
content type declared for them, and who attached them and when, belong to each
attachment, and a reader is shown those of an attachment they may read.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cfm.authz import SiteAccess
from cfm.config import Settings
from cfm.database import build_engine
from cfm.evidence import EvidenceStore, StoredObject
from cfm.main import create_app
from cfm.migrate import upgrade_to_head
from cfm.models import (
    Asset,
    AuditEntry,
    EvidenceAttachment,
    EvidenceDeclaration,
    EvidenceObject,
    Location,
    MaintenanceOrder,
    SiteGrant,
    User,
)
from cfm.services.evidence import declaration_of, file_shown_as, store_and_attach

from .conftest import (
    ACTOR,
    Work,
    create_scoped_user,
    interleave,
    populate_site,
    ready_store,
    refusal,
)

Headers = dict[str, str]

CONTENT = b"infrared scan of the main breaker"

FILES = {
    "A": ("north hall, breaker 1.jpg", "image/jpeg"),
    "B": ("prüfbericht-süd.pdf", "application/pdf"),
}
"""What the uploader on each site declares for the same bytes."""

TARGETS = {
    "test": "commissioning-tests",
    "punch_item": "punch-items",
    "order": "maintenance-orders",
    "permit": "work-permits",
}
"""The records that take evidence, by their names in ``populate_site``."""

OBJECT_DECLARATION = ("filename", "content_type", "uploaded_by", "created_at")


async def _attach(
    client: AsyncClient, site: dict[str, Any], suffix: str, headers: Headers, target: str = "order"
) -> dict[str, Any]:
    """Attach the bytes to a record of the site, as its uploader declares them."""
    filename, content_type = FILES[suffix]
    response = await client.post(
        f"/api/v1/{TARGETS[target]}/{site[target]['id']}/evidence-files",
        files={"file": (filename, CONTENT, content_type)},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    attachment: dict[str, Any] = response.json()
    return attachment


async def _read(client: AsyncClient, path: str, headers: Headers) -> Response:
    response = await client.get(f"/api/v1/{path}", headers=headers)
    assert response.status_code == 200, f"{path}: {response.text}"
    return response


def _assert_download(response: Response, suffix: str) -> None:
    """The exact bytes, under the filename and the content type declared on that site."""
    filename, content_type = FILES[suffix]
    fallback = filename.encode("ascii", "replace").decode().replace("?", "_")
    assert response.content == CONTENT
    assert response.headers["content-type"] == content_type
    assert response.headers["content-disposition"] == (
        f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"
    )
    assert response.headers["x-content-type-options"] == "nosniff"


def _declared_on(suffix: str, attachment: dict[str, Any]) -> dict[str, Any]:
    """The four fields of the object as an attachment of that site states them."""
    filename, content_type = FILES[suffix]
    return {
        "filename": filename,
        "content_type": content_type,
        "uploaded_by": f"uploader-{suffix.lower()}",
        "created_at": attachment["attached_at"],
    }


async def _two_sites(
    client: AsyncClient, order: Iterable[str]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Headers]]:
    """The same bytes attached on two sites, in this order, each by its own engineer."""
    sites = {suffix: await populate_site(client, suffix) for suffix in "AB"}
    uploaders = {}
    for suffix, site in sites.items():
        _, uploaders[suffix] = await create_scoped_user(
            client, f"uploader-{suffix.lower()}", site_ids=[site["site"]["id"]]
        )
    attached = {
        suffix: await _attach(client, sites[suffix], suffix, uploaders[suffix]) for suffix in order
    }
    return sites, attached, uploaders


@pytest.mark.anyio
@pytest.mark.parametrize("order", ["AB", "BA"], ids=["a_first", "b_first"])
async def test_identical_bytes_on_two_sites_keep_their_own_declarations(
    client: AsyncClient, app: FastAPI, order: str
) -> None:
    sites, attached, uploaders = await _two_sites(client, order)
    object_id = attached["A"]["evidence_object"]["id"]
    assert attached["B"]["evidence_object"]["id"] == object_id

    for suffix, other in ("AB", "BA"):
        _, viewer = await create_scoped_user(
            client,
            f"viewer-{suffix.lower()}",
            role="viewer",
            site_ids=[sites[suffix]["site"]["id"]],
        )
        order_id = sites[suffix]["order"]["id"]
        attachment = attached[suffix]
        for reader in (uploaders[suffix], viewer):
            listing = await _read(client, f"maintenance-orders/{order_id}/evidence-files", reader)
            metadata = await _read(client, f"evidence-objects/{object_id}", reader)
            content = await _read(client, f"evidence-objects/{object_id}/content", reader)
            trail = await _read(client, "audit-entries?limit=200", reader)

            assert listing.json() == [attachment]
            assert metadata.json() == attachment["evidence_object"]
            declared = _declared_on(suffix, attachment)
            assert {field: metadata.json()[field] for field in OBJECT_DECLARATION} == declared
            assert (attachment["filename"], attachment["content_type"]) == FILES[suffix]
            assert attachment["declaration_origin"] == "attach"
            _assert_download(content, suffix)

            shown = "\n".join(
                [json.dumps(attachment, ensure_ascii=False)]
                + [answer.text for answer in (listing, metadata, trail)]
                + [str(answer.headers) for answer in (listing, metadata, content, trail)]
            )
            filename, content_type = FILES[other]
            theirs = [filename, quote(filename, safe=""), content_type, f"uploader-{other.lower()}"]
            theirs += [attached[other]["attached_at"], sites[other]["order"]["id"]]
            assert [value for value in theirs if value in shown] == []

    with app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(EvidenceObject)) == 1
        assert session.scalar(select(func.count()).select_from(EvidenceAttachment)) == 2
    stored = [path for path in Path(app.state.settings.evidence_dir).rglob("*") if path.is_file()]
    assert [path.name for path in stored] == [attached["A"]["evidence_object"]["sha256"]]


@pytest.mark.anyio
@pytest.mark.parametrize("order", ["AB", "BA"], ids=["a_first", "b_first"])
async def test_an_object_shows_the_earliest_attachment_that_the_reader_may_read(
    client: AsyncClient, order: str
) -> None:
    sites, attached, uploaders = await _two_sites(client, order)
    # A later one on a site that has one already changes nothing there.
    for suffix in "AB":
        again = await _attach(client, sites[suffix], "BA"["AB".index(suffix)], ACTOR, "permit")
        assert again["evidence_object"]["id"] == attached[suffix]["evidence_object"]["id"]
        assert again["evidence_object"]["uploaded_by"] == "test-engineer"
    path = f"evidence-objects/{attached['A']['evidence_object']['id']}"
    _, of_both = await create_scoped_user(
        client, "of-both", site_ids=[site["site"]["id"] for site in sites.values()]
    )
    readers = [(uploaders["A"], "A"), (uploaders["B"], "B"), (of_both, order[0]), (ACTOR, order[0])]
    for reader, suffix in readers:
        assert (await _read(client, path, reader)).json() == attached[suffix]["evidence_object"]
        _assert_download(await _read(client, f"{path}/content", reader), suffix)


@pytest.mark.anyio
async def test_the_attach_entry_no_longer_reports_deduplication(client: AsyncClient) -> None:
    """The entries of the first upload and of the second one have the same fields."""
    sites, attached, _ = await _two_sites(client, "AB")
    for suffix, attachment in attached.items():
        trail = await _read(
            client, f"audit-entries?entity_id={sites[suffix]['order']['id']}", ACTOR
        )
        entry = trail.json()["items"][0]
        assert entry["action"] == "evidence_attached"
        assert entry["withheld"] == []
        assert entry["resource_scope"] == f"site:{sites[suffix]['site']['id']}"
        filename, content_type = FILES[suffix]
        assert entry["after"] == {
            "attachment_id": attachment["id"],
            "evidence_object_id": attachment["evidence_object"]["id"],
            "sha256": attachment["evidence_object"]["sha256"],
            "size_bytes": len(CONTENT),
            "filename": filename,
            "content_type": content_type,
            "note": None,
        }


@pytest.mark.anyio
async def test_an_attachment_downloads_under_its_own_declaration(client: AsyncClient) -> None:
    """On each kind of record, for the site's readers. For the others there is nothing."""
    sites = {suffix: await populate_site(client, suffix) for suffix in "AB"}
    _, reader = await create_scoped_user(
        client, "reader-a", role="viewer", site_ids=[sites["A"]["site"]["id"]]
    )
    unknown = 2**31 - 1
    for target in TARGETS:
        theirs = await _attach(client, sites["B"], "B", ACTOR, target)
        ours = await _attach(client, sites["A"], "A", ACTOR, target)
        path = f"evidence-attachments/{ours['id']}"
        assert (await _read(client, path, reader)).json() == ours
        _assert_download(await _read(client, f"{path}/content", reader), "A")
        _assert_download(
            await _read(client, f"evidence-attachments/{theirs['id']}/content", ACTOR), "B"
        )
        for part in ("", "/content"):
            answers = []
            for number in (theirs["id"], unknown):
                address = f"/api/v1/evidence-attachments/{number}{part}"
                refused = await client.get(address, headers=reader)
                assert refused.status_code == 404
                body = refused.json()
                assert body.pop("instance") == address
                assert body.pop("detail") == f"Evidence attachment {number} was not found."
                answers.append(body)
            assert answers[0] == answers[1]
            assert answers[0]["error_code"] == "evidence.attachment_not_found"


@pytest.mark.anyio
async def test_an_attachment_number_that_no_row_can_have_is_refused(client: AsyncClient) -> None:
    for number in (0, 2**31, 2**70):
        response = await client.get(f"/api/v1/evidence-attachments/{number}")
        assert response.status_code == 422, number


@pytest.mark.anyio
async def test_a_corrupted_attachment_is_refused_not_served(
    client: AsyncClient, app: FastAPI
) -> None:
    attached = await _attach(client, await populate_site(client, "A"), "A", ACTOR)
    store = EvidenceStore(app.state.settings.evidence_dir)
    store.object_path(attached["evidence_object"]["sha256"]).write_bytes(b"something else")
    refused = await client.get(f"/api/v1/evidence-attachments/{attached['id']}/content")
    assert (refused.status_code, refused.json()["error_code"]) == (500, "evidence.corrupted")


def test_the_schema_marks_the_declaration_of_an_object_as_deprecated(tmp_path: Path) -> None:
    settings = Settings(database_url=f"sqlite:///{(tmp_path / 'schema.db').as_posix()}")
    schemas = create_app(settings).openapi()["components"]["schemas"]
    fields = schemas["EvidenceObjectResponse"]["properties"]
    assert {name for name, field in fields.items() if field.get("deprecated")} == set(
        OBJECT_DECLARATION
    )
    assert set(OBJECT_DECLARATION) < set(schemas["EvidenceObjectResponse"]["required"])


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A database with an order in progress on each of two sites, and a user for both."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            user = User(username="ben", display_name="Ben", role="engineer", is_active=True)
            session.add(user)
            session.flush()
            session.add(SiteGrant(user_id=user.id, site_id=None))
            for code in ("SOUTH", "NORTH"):
                site = Location(kind="site", code=code, name=f"Campus {code}")
                session.add(site)
                session.flush()
                asset = Asset(
                    tag=f"UPS-{code}",
                    name="UPS",
                    asset_type="ups",
                    criticality="critical",
                    status="operational",
                    location_id=site.id,
                    site_id=site.id,
                )
                session.add(asset)
                session.flush()
                session.add(
                    MaintenanceOrder(
                        order_type="corrective",
                        status="in_progress",
                        asset_id=asset.id,
                        site_id=site.id,
                        title=code,
                        due_date=date(2026, 9, 1),
                    )
                )
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _upload(store: EvidenceStore, order: str) -> Work:
    """The upload of the bytes to an order, as the endpoint does it."""

    def work(session: Session) -> object:
        user = session.scalars(select(User)).one()
        target = session.scalars(
            select(MaintenanceOrder).where(MaintenanceOrder.title == order)
        ).one()
        SiteAccess(session, user).require_site(target.site_id)
        return store_and_attach(
            session,
            store,
            user.username,
            target=target,
            stream=io.BytesIO(CONTENT),
            declared_filename=f"{order.lower()}.jpg",
            declared_content_type="image/jpeg",
            note=None,
            max_bytes=1024,
        )

    return work


@pytest.mark.parametrize("stops_before", ["evidence_objects", "evidence_attachments"])
def test_concurrent_first_uploads_share_one_object(
    engine: Engine, tmp_path: Path, stops_before: str
) -> None:
    """The second upload runs while the first is about to insert, and neither fails."""
    store = ready_store(tmp_path)
    refusals = interleave(
        engine, _upload(store, "SOUTH"), f"INSERT INTO {stops_before}", _upload(store, "NORTH")
    )
    assert refusals == [None, None]
    with Session(engine) as session:
        stored = session.scalars(select(EvidenceObject)).one()
        attachments = session.scalars(select(EvidenceAttachment)).all()
        assert {attachment.evidence_object_id for attachment in attachments} == {stored.id}
        assert len(attachments) == 2


def test_two_uploads_of_the_same_bytes_to_one_record_attach_them_once(
    engine: Engine, tmp_path: Path
) -> None:
    upload = _upload(ready_store(tmp_path), "SOUTH")
    refusals = interleave(engine, upload, "INSERT INTO evidence_attachments", upload)
    assert refusals == [None, "evidence.already_attached"]


class _Interrupted(EvidenceStore):
    """A store where something else happens while the bytes are being written."""

    def __init__(self, root: Path, meanwhile: Callable[[], None]) -> None:
        super().__init__(root)
        self._meanwhile = meanwhile

    def write(self, chunks: Iterable[bytes]) -> StoredObject:
        stored = super().write(chunks)
        self._meanwhile()
        return stored


def test_a_record_that_closes_during_the_upload_takes_no_evidence(
    engine: Engine, tmp_path: Path
) -> None:
    def close() -> None:
        with Session(engine) as session:
            for order in session.scalars(select(MaintenanceOrder)):
                order.status = "done"
            session.commit()

    store = _Interrupted(tmp_path / "evidence", close)
    store.prepare(has_files=False)
    assert refusal(engine, _upload(store, "SOUTH")) == "evidence.target_not_active"
    with Session(engine) as session:
        assert session.scalars(select(EvidenceAttachment)).all() == []


def test_an_attachment_inserted_by_hand_has_no_recorded_declaration(
    engine: Engine, tmp_path: Path
) -> None:
    refusal(engine, _upload(ready_store(tmp_path), "SOUTH"))
    with Session(engine) as session:
        stored = session.scalars(select(EvidenceObject)).one()
        order = select(MaintenanceOrder.id).where(MaintenanceOrder.title == "NORTH")
        session.add(
            EvidenceAttachment(
                evidence_object_id=stored.id,
                order_id=session.scalars(order).one(),
                attached_by="ben",
            )
        )
        session.commit()
        by_upload, by_hand = session.scalars(
            select(EvidenceAttachment).order_by(EvidenceAttachment.id)
        )
        assert declaration_of(by_upload).origin == "attach"
        entry = session.scalars(select(AuditEntry)).one()
        assert declaration_of(by_upload).source_audit_entry_id == entry.id
        assert file_shown_as(by_upload) == ("south.jpg", "image/jpeg")
        assert declaration_of(by_hand).origin == "unrecorded"
        assert file_shown_as(by_hand) == (
            f"evidence-{stored.sha256[:12]}",
            "application/octet-stream",
        )


@pytest.mark.parametrize(
    "contradiction",
    [
        {"origin": "guessed", "filename": "a.pdf", "content_type": "application/pdf"},
        {"origin": "attach"},
        {"origin": "unrecorded", "filename": "a.pdf", "content_type": "application/pdf"},
        {"origin": "attach", "filename": "a.pdf"},
    ],
    ids=["unknown_origin", "attach_without_a_file", "unrecorded_with_a_file", "half_a_file"],
)
def test_the_database_refuses_a_declaration_that_contradicts_itself(
    engine: Engine, contradiction: dict[str, str]
) -> None:
    """The constraints are looked at before the attachment, so none is needed here."""
    with Session(engine) as session:
        session.add(EvidenceDeclaration(attachment_id=1, **contradiction))
        with pytest.raises(IntegrityError, match="ck_evidence_declarations"):
            session.commit()
