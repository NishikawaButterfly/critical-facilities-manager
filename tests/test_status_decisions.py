"""A decision that depends on a status is made on the row as it stands.

Two requests meet at the same record: the first stops just before it writes,
and the second runs meanwhile. The second has to get the answer it would get
if it came later, and a refused request leaves nothing in the audit trail.
The orders and the issue of their permits have more cases in
``test_order_decisions.py``.
"""

from __future__ import annotations

import ast
import io
import re
from collections.abc import Callable, Iterator
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from sqlalchemy import Boolean, Engine, event, func, select
from sqlalchemy.orm import Session

from cfm import services
from cfm.api.assets import transition_asset_endpoint
from cfm.api.commissioning import (
    add_evidence_endpoint,
    create_punch_item_endpoint,
    create_test_endpoint,
    record_fail,
    record_pass,
)
from cfm.api.constraints import retire_constraint_endpoint
from cfm.api.incidents import (
    create_corrective_order_endpoint,
    dismiss_incident,
    start_investigation,
)
from cfm.api.maintenance import cancel_order, start_order
from cfm.api.permits import (
    create_permit_endpoint,
    decline_permit,
    issue_permit,
    revoke_permit,
)
from cfm.api.procedures import (
    approve_procedure_endpoint,
    create_new_version_endpoint,
    retire_procedure_endpoint,
    update_procedure_endpoint,
)
from cfm.api.punch_items import close_punch_item, start_punch_item
from cfm.api.punch_items import create_punch_item_endpoint as raise_punch_item_endpoint
from cfm.api.users import (
    create_site_grant_endpoint,
    create_token_endpoint,
    deactivate_user_endpoint,
    delete_site_grant_endpoint,
    revoke_token_endpoint,
)
from cfm.config import Settings
from cfm.database import Base, build_engine
from cfm.domain import AssetStatus, PunchItemCategory, PunchItemSeverity, UserRole
from cfm.evidence import EvidenceStore
from cfm.migrate import upgrade_to_head
from cfm.models import (
    ApiToken,
    Asset,
    CommissioningTest,
    Constraint,
    ConstraintMember,
    Incident,
    Location,
    MaintenanceOrder,
    Procedure,
    PunchItem,
    SiteGrant,
    User,
    WorkPermit,
)
from cfm.schemas import (
    ApiTokenCreate,
    AssetTransition,
    CommissioningEvidenceCreate,
    CommissioningTestCreate,
    CommissioningTestPunchItem,
    CommissioningTestRecord,
    IncidentCorrectiveOrder,
    ProcedureUpdate,
    PunchItemClose,
    PunchItemCreate,
    SiteGrantCreate,
    WorkPermitCreate,
    WorkPermitDecline,
)
from cfm.services.evidence import store_and_attach

from .conftest import (
    Work,
    interleave,
    ready_store,
    refusal,
    refusal_of_the_second,
    request_on,
    trail,
)

WORK = {"asset_id": "ups-1", "site_id": "site", "title": "Battery cabinet"}


def _records() -> list[Base]:
    """One of each record, in a status that something can still follow."""
    procedure = {"kind": "mop", "title": "Swap", "steps": ["Isolate."], "last_edited_by": "priya"}
    permit = {
        "order_id": "order",
        "site_id": "site",
        "scope": "Battery cabinet.",
        "requested_by": "priya",
    }
    due = date(2026, 9, 1)
    order = {**WORK, "order_type": "preventive", "due_date": due}
    test = {**WORK, "planned_date": due}
    punch_item = {**WORK, "category": "defect", "severity": "major"}
    return [
        SiteGrant(id="grant", user_id="ben", site_id=None),
        ApiToken(id="token", user_id="ben", label="test", token_hash="0" * 64),
        Procedure(id="draft", status="draft", version=1, **procedure),
        Procedure(id="approved", status="approved", version=1, **procedure),
        MaintenanceOrder(id="order", status="scheduled", **order),
        MaintenanceOrder(id="without-permits", status="scheduled", **order),
        WorkPermit(id="requested", status="requested", procedure_id="approved", **permit),
        WorkPermit(id="issued", status="issued", **permit),
        Incident(id="incident", status="open", severity="high", **WORK),
        Incident(id="investigated", status="investigating", severity="high", **WORK),
        CommissioningTest(id="test", status="pending", **test),
        CommissioningTest(id="failed", status="failed", **test),
        PunchItem(id="punch-item", status="open", **punch_item),
        PunchItem(id="started", status="in_progress", started_by="priya", **punch_item),
        Constraint(
            id="pair",
            kind="mutual_exclusive_maintenance",
            name="UPS pair",
            status="active",
            members=[ConstraintMember(asset_id=unit) for unit in ("ups-1", "ups-2")],
        ),
    ]


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A site with two units, one record of each kind on the first, and no trail."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            for name, role in (("ada", "admin"), ("eve", "admin"), ("ben", "engineer")):
                session.add(User(id=name, username=name, display_name=name, role=role))
            session.add(Location(id="site", kind="site", code="HOME", name="Campus"))
            session.flush()
            unit = {"name": "UPS", "asset_type": "ups", "criticality": "critical"}
            for tag in ("ups-1", "ups-2"):
                place = {"location_id": "site", "site_id": "site"}
                session.add(Asset(id=tag, tag=tag, status="operational", **unit, **place))
            session.flush()
            for record in _records():
                session.add(record)
                session.flush()
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _asks(endpoint: Callable[..., object], *arguments: object) -> Work:
    """A request of ``ada`` to an endpoint that checks site grants."""
    return lambda session: request_on(endpoint, session, *arguments)


def _administers(endpoint: Callable[..., object], *arguments: object, actor: str = "ada") -> Work:
    """A request to an endpoint of the accounts, which are on no site."""
    return lambda session: endpoint(*arguments, session, actor)


RESULT = CommissioningTestRecord(witness="ben")
PASS = _asks(record_pass, "test", RESULT)
FAIL = _asks(record_fail, "test", RESULT)
NOTE = _asks(add_evidence_endpoint, "test", CommissioningEvidenceCreate(note="Held for 10 min."))
EDIT = _asks(update_procedure_endpoint, "draft", ProcedureUpdate(title="Swap both"))
APPROVE = _asks(approve_procedure_endpoint, "draft")
RETIRE = _asks(retire_procedure_endpoint, "approved")
NEW_VERSION = _asks(create_new_version_endpoint, "approved")
ISSUE = _asks(issue_permit, "requested")
DECLINE = _asks(decline_permit, "requested", WorkPermitDecline(reason="Raised twice."))
START = _asks(
    partial(start_order, settings=Settings(_env_file=None, permit_required_from="never")), "order"
)
RETIRE_PAIR = _asks(retire_constraint_endpoint, "pair")
CLOSE = _asks(close_punch_item, "started", PunchItemClose(closing_note="Guard fitted."))
CORRECT = _asks(
    create_corrective_order_endpoint,
    "incident",
    IncidentCorrectiveOrder(due_date=date(2026, 9, 1)),
)
OPEN_PUNCH_ITEM = _asks(
    create_punch_item_endpoint,
    "failed",
    CommissioningTestPunchItem(severity=PunchItemSeverity.MAJOR),
)
DEACTIVATE_BEN = _administers(deactivate_user_endpoint, "ben")
GRANT_SITE = _administers(create_site_grant_endpoint, "ben", SiteGrantCreate(site_id="site"))
DELETE_GRANT = _administers(delete_site_grant_endpoint, "ben", "grant")


class Change(NamedTuple):
    """Two requests that cannot both change the status of one record."""

    first: Work
    writes: str
    """How the statement starts that writes the first decision."""
    second: Work
    refusal: str
    trail: list[str]
    """What the first leaves in the trail."""


def _twice(work: Work, writes: str, refusal: str, *entries: str) -> Change:
    return Change(work, writes, work, refusal, list(entries))


CHANGES = {
    "assets.transition_asset": _twice(
        _asks(
            transition_asset_endpoint,
            "ups-1",
            AssetTransition(to_status=AssetStatus.UNDER_MAINTENANCE),
        ),
        "UPDATE assets SET status",
        "asset.invalid_transition",
        "ups-1: status_changed",
    ),
    "commissioning.record_result": Change(
        PASS,
        "UPDATE commissioning_tests SET status",
        FAIL,
        "commissioning_test.invalid_transition",
        ["test: status_changed"],
    ),
    "constraints.retire_constraint": _twice(
        RETIRE_PAIR,
        "UPDATE constraints SET status",
        "constraint.invalid_transition",
        "pair: status_changed",
        "ups-1: constraint_retired",
        "ups-2: constraint_retired",
    ),
    "incidents.transition_incident": _twice(
        _asks(start_investigation, "incident"),
        "UPDATE incidents SET status",
        "incident.invalid_transition",
        "incident: status_changed",
    ),
    "maintenance.transition_order": _twice(
        START,
        "UPDATE maintenance_orders SET status",
        "maintenance_order.invalid_transition",
        "order: status_changed",
    ),
    "permits.transition_permit": _twice(
        ISSUE,
        "UPDATE work_permits SET status",
        "work_permit.invalid_transition",
        "requested: status_changed",
    ),
    "procedures.approve_procedure": _twice(
        APPROVE,
        "UPDATE procedures SET status",
        "procedure.invalid_transition",
        "draft: status_changed",
    ),
    "procedures.retire_procedure": _twice(
        RETIRE,
        "UPDATE procedures SET status",
        "procedure.invalid_transition",
        "approved: status_changed",
    ),
    "punch_items.transition_punch_item": _twice(
        _asks(start_punch_item, "punch-item"),
        "UPDATE punch_items SET status",
        "punch_item.invalid_transition",
        "punch-item: status_changed",
    ),
    "tokens.revoke_token": _twice(
        _administers(revoke_token_endpoint, "ben", "token"),
        "UPDATE api_tokens SET revoked",
        "api_token.already_revoked",
        "token: revoked",
    ),
    "users.deactivate_user": _twice(
        DEACTIVATE_BEN,
        "UPDATE users SET is_active",
        "user.already_inactive",
        "ben: deactivated",
    ),
}
"""Every service function that changes a status, and two requests that meet in it."""

STATUSES = {
    column.key
    for mapper in Base.registry.mappers
    for column in mapper.columns
    if column.key == "status" or isinstance(column.type, Boolean)
}


def _changes_status(node: ast.AST) -> bool:
    """Whether this sets a status: by assignment, ``setattr`` or a bulk update."""
    if isinstance(node, ast.Attribute):
        return node.attr in STATUSES and isinstance(node.ctx, ast.Store)
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name) and node.func.id == "setattr":
        return isinstance(node.args[1], ast.Constant) and node.args[1].value in STATUSES
    is_update = isinstance(node.func, ast.Attribute) and node.func.attr == "values"
    return is_update and any(keyword.arg in STATUSES for keyword in node.keywords)


def _functions_that_change_a_status(source: str) -> set[str]:
    return {
        function.name
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.FunctionDef)
        and any(_changes_status(node) for node in ast.walk(function))
    }


def test_every_service_function_that_changes_a_status_is_known() -> None:
    """A new one has to be added to ``CHANGES``, with two requests that meet in it."""
    assert {"status", "is_active", "revoked"} == STATUSES
    found = {
        f"{path.stem}.{name}"
        for path in Path(services.__path__[0]).glob("*.py")
        for name in _functions_that_change_a_status(path.read_text(encoding="utf-8"))
    }
    assert found == set(CHANGES)


@pytest.mark.parametrize(
    "statement",
    [
        "order.status = 'done'",
        "order.title, order.status = 'x', 'done'",
        "setattr(order, 'status', 'done')",
        "session.execute(update(User).values(is_active=False))",
    ],
)
def test_a_new_function_that_changes_a_status_is_found(statement: str) -> None:
    assert _functions_that_change_a_status(f"def new():\n    {statement}") == {"new"}


@pytest.mark.parametrize("function", CHANGES)
def test_a_change_of_status_is_decided_on_the_row_as_it_stands(
    engine: Engine, function: str
) -> None:
    change = CHANGES[function]
    refused = refusal_of_the_second(engine, change.first, change.writes, change.second)
    assert refused == change.refusal
    assert trail(engine) == change.trail


def test_an_approval_waits_for_an_edit_under_way(engine: Engine) -> None:
    """One person sent both, so the approval meets the rule about two people."""
    refused = refusal_of_the_second(engine, EDIT, "UPDATE procedures SET title", APPROVE)
    assert refused == "procedure.approver_must_differ"
    assert trail(engine) == ["draft: updated"]


def test_an_edit_waits_for_an_approval_under_way(engine: Engine) -> None:
    refused = refusal_of_the_second(engine, APPROVE, "UPDATE procedures SET status", EDIT)
    assert refused == "procedure.not_editable"
    assert trail(engine) == ["draft: status_changed"]


def test_a_new_version_waits_for_a_retirement_under_way(engine: Engine) -> None:
    refused = refusal_of_the_second(engine, RETIRE, "UPDATE procedures SET status", NEW_VERSION)
    assert refused == "procedure.not_approved"
    assert trail(engine) == ["approved: status_changed"]


@pytest.mark.parametrize(
    ("work", "refused"),
    [
        (
            _asks(
                create_permit_endpoint,
                WorkPermitCreate(order_id="order", procedure_id="approved", scope="Cabinet."),
            ),
            "work_permit.procedure_not_approved",
        ),
        (
            _asks(
                create_test_endpoint,
                CommissioningTestCreate(
                    asset_id="ups-1",
                    procedure_id="approved",
                    title="Load transfer",
                    planned_date=date(2026, 9, 1),
                ),
            ),
            "commissioning_test.procedure_not_approved",
        ),
    ],
)
def test_no_new_work_names_a_procedure_that_is_being_retired(
    engine: Engine, work: Work, refused: str
) -> None:
    assert refusal_of_the_second(engine, RETIRE, "UPDATE procedures SET status", work) == refused
    assert trail(engine) == ["approved: status_changed"]


@pytest.mark.parametrize(("first", "second"), [(ISSUE, DECLINE), (DECLINE, ISSUE)])
def test_a_request_is_issued_or_declined_and_not_both(
    engine: Engine, first: Work, second: Work
) -> None:
    refused = refusal_of_the_second(engine, first, "UPDATE work_permits SET status", second)
    assert refused == "work_permit.invalid_transition"
    assert trail(engine) == ["requested: status_changed"]


def test_an_asset_does_not_enter_service_while_a_blocking_item_is_raised(engine: Engine) -> None:
    with Session(engine) as session:
        session.get_one(Asset, "ups-1").status = "under_maintenance"
        session.commit()
    item = PunchItemCreate(
        asset_id="ups-1",
        category=PunchItemCategory.SAFETY,
        severity=PunchItemSeverity.BLOCKING,
        title="Guard missing",
    )
    enter = AssetTransition(to_status=AssetStatus.OPERATIONAL)
    refused = refusal_of_the_second(
        engine,
        _asks(raise_punch_item_endpoint, item),
        "INSERT INTO punch_items",
        _asks(transition_asset_endpoint, "ups-1", enter),
    )
    assert refused == "asset.blocking_punch_items"
    with Session(engine) as session:
        assert session.get_one(Asset, "ups-1").status == "under_maintenance"


def test_a_note_waits_for_a_result_under_way(engine: Engine) -> None:
    refused = refusal_of_the_second(engine, PASS, "UPDATE commissioning_tests SET status", NOTE)
    assert refused == "commissioning_test.not_pending"
    assert trail(engine) == ["test: status_changed"]


def test_a_result_waits_for_a_note_under_way(engine: Engine) -> None:
    refusals = interleave(engine, NOTE, "INSERT INTO commissioning_evidence", PASS)
    assert refusals == [None, None]
    assert trail(engine) == ["test: evidence_added", "test: status_changed"]


def _uploads(store: EvidenceStore, model: type[Any], record_id: str) -> Work:
    """The upload of a file to a record, as the endpoint does it."""

    def work(session: Session) -> object:
        return store_and_attach(
            session,
            store,
            "ada",
            target=session.get_one(model, record_id),
            stream=io.BytesIO(b"infrared scan"),
            declared_filename="scan.jpg",
            declared_content_type="image/jpeg",
            note=None,
            max_bytes=1024,
        )

    return work


@pytest.mark.parametrize(
    ("closes", "writes", "target"),
    [
        (PASS, "UPDATE commissioning_tests SET status", (CommissioningTest, "test")),
        (CLOSE, "UPDATE punch_items SET status", (PunchItem, "started")),
        (_asks(revoke_permit, "issued"), "UPDATE work_permits SET status", (WorkPermit, "issued")),
        (
            _asks(cancel_order, "without-permits"),
            "UPDATE maintenance_orders SET status",
            (MaintenanceOrder, "without-permits"),
        ),
    ],
)
def test_an_upload_waits_for_the_end_of_its_record(
    engine: Engine, tmp_path: Path, closes: Work, writes: str, target: tuple[type[Any], str]
) -> None:
    upload = _uploads(ready_store(tmp_path), *target)
    refused = refusal_of_the_second(engine, closes, writes, upload)
    assert refused == "evidence.target_not_active"
    assert trail(engine) == [f"{target[1]}: status_changed"]


def test_a_result_waits_for_an_upload_under_way(engine: Engine, tmp_path: Path) -> None:
    upload = _uploads(ready_store(tmp_path), CommissioningTest, "test")
    assert interleave(engine, upload, "INSERT INTO evidence_attachments", PASS) == [None, None]
    assert trail(engine) == ["test: evidence_attached", "test: status_changed"]


@pytest.mark.parametrize(
    ("work", "writes", "refused", "model"),
    [
        (
            CORRECT,
            "INSERT INTO maintenance_orders",
            "incident.corrective_order_exists",
            MaintenanceOrder,
        ),
        (
            OPEN_PUNCH_ITEM,
            "INSERT INTO punch_items",
            "commissioning_test.punch_item_exists",
            PunchItem,
        ),
    ],
)
def test_a_link_that_may_exist_once_is_made_once(
    engine: Engine, work: Work, writes: str, refused: str, model: type[Any]
) -> None:
    def count() -> int:
        with Session(engine) as session:
            return session.scalar(select(func.count()).select_from(model)) or 0

    before = count()
    assert refusal_of_the_second(engine, work, writes, work) == refused
    assert count() == before + 1
    assert len(trail(engine)) == 3


def test_an_incident_that_is_being_closed_gets_no_corrective_order(engine: Engine) -> None:
    dismiss = _asks(dismiss_incident, "investigated")
    correct = _asks(
        create_corrective_order_endpoint,
        "investigated",
        IncidentCorrectiveOrder(due_date=date(2026, 9, 1)),
    )
    refused = refusal_of_the_second(engine, dismiss, "UPDATE incidents SET status", correct)
    assert refused == "incident.not_active"
    assert trail(engine) == ["investigated: status_changed"]


def test_two_administrators_cannot_deactivate_each_other(engine: Engine) -> None:
    refused = refusal_of_the_second(
        engine,
        _administers(deactivate_user_endpoint, "eve", actor="ada"),
        "UPDATE users SET is_active",
        _administers(deactivate_user_endpoint, "ada", actor="eve"),
    )
    assert refused == "user.last_active_admin"
    assert trail(engine) == ["eve: deactivated"]
    with Session(engine) as session:
        administrators = select(User.id).where(User.role == UserRole.ADMIN.value, User.is_active)
        assert session.scalars(administrators).all() == ["ada"]


@pytest.mark.parametrize(
    ("work", "refused"),
    [
        (GRANT_SITE, "site_grant.user_inactive"),
        (
            _administers(create_token_endpoint, "ben", ApiTokenCreate(label="late")),
            "api_token.user_inactive",
        ),
    ],
)
def test_a_user_who_is_being_deactivated_receives_nothing(
    engine: Engine, work: Work, refused: str
) -> None:
    writes = "UPDATE users SET is_active"
    assert refusal_of_the_second(engine, DEACTIVATE_BEN, writes, work) == refused
    assert trail(engine) == ["ben: deactivated"]


def test_a_grant_is_deleted_once(engine: Engine) -> None:
    refused = refusal_of_the_second(engine, DELETE_GRANT, "DELETE FROM site_grants", DELETE_GRANT)
    assert refused == "site_grant.not_found"
    assert trail(engine) == ["grant: deleted"]


def _tables_locked(engine: Engine, work: Work) -> list[str]:
    """The tables that a request locks rows of, in order.

    On SQLite each lock starts with an update that matches no row.
    """
    pattern = r"UPDATE (\w+) SET id = id WHERE false"
    if engine.dialect.name == "postgresql":
        pattern = r"SELECT .*?\sFROM (\w+)\s.*\sFOR (?:KEY SHARE|UPDATE)"
    tables: list[str] = []

    def note(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        lock = re.match(pattern, statement, re.DOTALL)
        if lock and lock[1] not in tables[-1:]:
            tables.append(lock[1])

    event.listen(engine, "before_cursor_execute", note)
    try:
        assert refusal(engine, work) is None
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return tables


@pytest.mark.parametrize(
    ("work", "tables"),
    [
        pytest.param(START, ["assets", "maintenance_orders", "constraints"], id="start an order"),
        pytest.param(
            ISSUE, ["maintenance_orders", "procedures", "work_permits"], id="issue a permit"
        ),
        pytest.param(CORRECT, ["assets", "incidents"], id="corrective order"),
        pytest.param(OPEN_PUNCH_ITEM, ["assets", "commissioning_tests"], id="punch item of a test"),
        pytest.param(RETIRE_PAIR, ["assets", "constraints"], id="retire a constraint"),
        pytest.param(GRANT_SITE, ["users", "locations"], id="grant a site"),
    ],
)
def test_the_locks_are_taken_in_the_documented_order(
    engine: Engine, work: Work, tables: list[str]
) -> None:
    """The order is in docs/architecture/locks.md."""
    assert _tables_locked(engine, work) == tables
