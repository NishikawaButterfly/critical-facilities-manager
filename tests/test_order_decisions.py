"""A decision about an order holds until it is written.

Starting, completing or cancelling an order, and issuing a permit for it, each
read first and write afterwards. These tests stop one of two requests just
before it writes and let the other run. The outcome has to be the one of the
same two requests sent one after the other: the second is judged on what the
first left, and a refused request leaves nothing in the audit trail.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from functools import partial
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from cfm.api.constraints import create_constraint_endpoint
from cfm.api.maintenance import (
    cancel_order,
    complete_order,
    schedule_order,
    start_order,
    update_order_endpoint,
)
from cfm.api.permits import issue_permit, revoke_permit
from cfm.api.procedures import retire_procedure_endpoint
from cfm.config import Settings
from cfm.database import build_engine
from cfm.domain import ConstraintKind, MaintenanceOrderStatus
from cfm.errors import DomainError
from cfm.migrate import upgrade_to_head
from cfm.models import (
    Asset,
    AuditEntry,
    Constraint,
    ConstraintMember,
    Location,
    MaintenanceOrder,
    Procedure,
    SiteGrant,
    User,
    WorkPermit,
)
from cfm.schemas import (
    ConstraintCreate,
    MaintenanceOrderComplete,
    MaintenanceOrderResponse,
    MaintenanceOrderUpdate,
)
from cfm.services.locks import lock_rows

from .conftest import Work, interleave, refusal, request_on

# How the statement starts that writes each decision.
MOVES_ORDER = "UPDATE maintenance_orders SET status"
EDITS_ORDER = "UPDATE maintenance_orders SET title"
MOVES_PERMIT = "UPDATE work_permits SET status"
RETIRES = "UPDATE procedures SET status"

CLASH = "maintenance_order.mutual_exclusion_conflict"


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """A site with the units ``ups-1`` and ``ups-2``, a scheduled order on each, and no trail."""
    upgrade_to_head(database_url)
    engine = build_engine(database_url)
    try:
        with Session(engine) as session:
            session.add(User(id="ben", username="ben", display_name="B", role="engineer"))
            session.add(Location(id="site", kind="site", code="HOME", name="Campus"))
            session.flush()
            session.add(SiteGrant(user_id="ben", site_id=None))
            for unit in ("ups-1", "ups-2"):
                session.add(
                    Asset(
                        id=unit,
                        tag=unit,
                        name="UPS",
                        asset_type="ups",
                        criticality="critical",
                        status="operational",
                        location_id="site",
                        site_id="site",
                    )
                )
                session.flush()
                session.add(
                    MaintenanceOrder(
                        id=f"order-{unit}",
                        order_type="preventive",
                        status="scheduled",
                        asset_id=unit,
                        site_id="site",
                        title=f"Inspect {unit}",
                        due_date=date(2026, 9, 1),
                    )
                )
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _set_order(engine: Engine, status: str) -> None:
    with Session(engine) as session:
        session.get_one(MaintenanceOrder, "order-ups-1").status = status
        session.commit()


def _bind(engine: Engine) -> None:
    """Allow work on one of the two units at a time."""
    with Session(engine) as session:
        session.add(
            Constraint(
                id="pair",
                kind="mutual_exclusive_maintenance",
                name="UPS pair",
                status="active",
                members=[ConstraintMember(asset_id=unit) for unit in ("ups-1", "ups-2")],
            )
        )
        session.commit()


def _request_permit(engine: Engine, status: str = "requested") -> None:
    """Request a permit for the order on ``ups-1``, under an approved procedure."""
    with Session(engine) as session:
        session.add(
            Procedure(
                id="mop",
                kind="mop",
                status="approved",
                title="Battery replacement",
                steps=["Isolate."],
                version=1,
                last_edited_by="priya",
            )
        )
        session.flush()
        session.add(
            WorkPermit(
                id="permit",
                order_id="order-ups-1",
                procedure_id="mop",
                site_id="site",
                scope="Battery cabinet.",
                status=status,
                requested_by="priya",
            )
        )
        session.commit()


def _schedule(session: Session) -> object:
    return request_on(schedule_order, session, "order-ups-1")


START = partial(start_order, settings=Settings(_env_file=None, permit_required_from="never"))


def _start(session: Session) -> object:
    return request_on(START, session, "order-ups-1")


def _start_the_other(session: Session) -> object:
    return request_on(START, session, "order-ups-2")


def _start_under_a_permit(session: Session) -> object:
    start = partial(start_order, settings=Settings(_env_file=None, permit_required_from="low"))
    return request_on(start, session, "order-ups-1")


def _complete(session: Session) -> object:
    notes = MaintenanceOrderComplete(completion_notes="Replaced.")
    return request_on(complete_order, session, "order-ups-1", notes)


def _cancel(session: Session) -> object:
    return request_on(cancel_order, session, "order-ups-1")


def _edit(session: Session) -> object:
    title = MaintenanceOrderUpdate(title="Inspect it twice")
    return request_on(update_order_endpoint, session, "order-ups-1", title)


def _issue(session: Session) -> object:
    return request_on(issue_permit, session, "permit")


def _revoke(session: Session) -> object:
    return request_on(revoke_permit, session, "permit")


def _retire(session: Session) -> object:
    return request_on(retire_procedure_endpoint, session, "mop")


def _statuses(engine: Engine, model: Any = MaintenanceOrder) -> list[str]:
    """The status of each record of a kind, in the order of their ids."""
    with Session(engine) as session:
        return list(session.scalars(select(model.status).order_by(model.id)))


def _trail(engine: Engine) -> list[str]:
    """What the audit trail holds, oldest first."""
    with Session(engine) as session:
        return [
            f"{entry.entity_id}: {(entry.before or {}).get('status', entry.action)}"
            f" -> {(entry.after or {}).get('status', '')}".removesuffix(" -> ")
            for entry in session.scalars(select(AuditEntry).order_by(AuditEntry.id))
        ]


def test_rows_are_locked_in_the_order_of_their_ids(engine: Engine) -> None:
    """Two requests that need the same two constraints then cannot hold one each."""
    with Session(engine) as session:
        for name in ("b", "c", "a"):
            session.add(Constraint(id=name, kind="advisory", name=name, status="active"))
            session.flush()
        session.commit()
        rows = lock_rows(session, Constraint, Constraint.id != "c")
        assert [row.id for row in rows] == ["a", "b"]


@pytest.mark.parametrize(
    ("status", "first", "second", "path"),
    [
        ("scheduled", _cancel, _start, ["cancelled"]),
        ("scheduled", _start, _cancel, ["in_progress", "cancelled"]),
        ("scheduled", _start, _start, ["in_progress"]),
        ("draft", _cancel, _schedule, ["cancelled"]),
        ("draft", _schedule, _cancel, ["scheduled", "cancelled"]),
        ("in_progress", _cancel, _complete, ["cancelled"]),
        ("in_progress", _complete, _cancel, ["done"]),
    ],
)
def test_two_transitions_of_one_order_run_one_after_the_other(
    engine: Engine,
    status: str,
    first: Work,
    second: Work,
    path: list[str],
) -> None:
    """``path`` is where the order goes. If it has one step, the second request is refused."""
    _set_order(engine, status)
    refused = "maintenance_order.invalid_transition" if len(path) == 1 else None
    assert interleave(engine, first, MOVES_ORDER, second) == [None, refused]
    assert _statuses(engine)[0] == path[-1]
    steps = zip([status, *path], path, strict=False)
    assert _trail(engine) == [f"order-ups-1: {was} -> {became}" for was, became in steps]


def test_an_edit_waits_for_a_start_under_way(engine: Engine) -> None:
    refusals = interleave(engine, _start, MOVES_ORDER, _edit)
    assert refusals == [None, "maintenance_order.not_editable"]
    assert _trail(engine) == ["order-ups-1: scheduled -> in_progress"]
    with Session(engine) as session:
        assert session.get_one(MaintenanceOrder, "order-ups-1").title == "Inspect ups-1"


def test_a_start_waits_for_an_edit_under_way(engine: Engine) -> None:
    """What starts is the order as it was edited."""
    started: list[str] = []

    def start(session: Session) -> object:
        order = _start(session)
        assert isinstance(order, MaintenanceOrderResponse)
        started.append(order.title)
        return order

    assert interleave(engine, _edit, EDITS_ORDER, start) == [None, None]
    assert started == ["Inspect it twice"]
    assert _trail(engine) == ["order-ups-1: updated", "order-ups-1: scheduled -> in_progress"]


def test_of_two_starts_under_one_constraint_one_goes_through(engine: Engine) -> None:
    """The other is told what it would be told if it came later."""
    _bind(engine)
    refused: list[tuple[int, str, str]] = []

    def start_the_other(session: Session) -> object:
        try:
            return _start_the_other(session)
        except DomainError as error:
            refused.append((error.status_code, error.error_code, error.detail))
            raise

    assert interleave(engine, _start, MOVES_ORDER, start_the_other) == [None, CLASH]
    assert _statuses(engine) == ["in_progress", "scheduled"]
    assert _trail(engine) == ["order-ups-1: scheduled -> in_progress"]
    assert refusal(engine, start_the_other) == CLASH
    at_once, afterwards = refused
    assert at_once == afterwards
    assert at_once[0] == 409


def test_a_new_constraint_waits_for_a_start_under_way(engine: Engine) -> None:
    """Or a start that the constraint has to refuse could not see the first one."""

    def bind_and_start_the_other(session: Session) -> object:
        pair = ConstraintCreate(
            kind=ConstraintKind.MUTUAL_EXCLUSIVE_MAINTENANCE,
            name="UPS pair",
            asset_ids=["ups-2", "ups-1"],
        )
        request_on(create_constraint_endpoint, session, pair)
        return _start_the_other(session)

    refusals = interleave(engine, _start, MOVES_ORDER, bind_and_start_the_other)
    assert refusals == [None, CLASH]
    assert _statuses(engine) == ["in_progress", "scheduled"]


@pytest.mark.parametrize(
    ("ends", "status"),
    [(_complete, MaintenanceOrderStatus.DONE), (_cancel, MaintenanceOrderStatus.CANCELLED)],
)
def test_a_permit_is_not_issued_while_its_order_ends(
    engine: Engine, ends: Callable[[Session], object], status: MaintenanceOrderStatus
) -> None:
    _set_order(engine, "in_progress")
    _request_permit(engine)
    refusals = interleave(engine, ends, MOVES_ORDER, _issue)
    assert refusals == [None, "work_permit.order_no_longer_active"]
    assert _statuses(engine, WorkPermit) == ["requested"]
    assert _trail(engine) == [f"order-ups-1: in_progress -> {status.value}"]


@pytest.mark.parametrize("ends", [_complete, _cancel])
def test_an_order_does_not_end_while_a_permit_is_being_issued(
    engine: Engine, ends: Callable[[Session], object]
) -> None:
    _set_order(engine, "in_progress")
    _request_permit(engine)
    refusals = interleave(engine, _issue, MOVES_PERMIT, ends)
    assert refusals == [None, "maintenance_order.open_permit"]
    assert _statuses(engine)[0] == "in_progress"
    assert _trail(engine) == ["permit: requested -> issued"]


def test_a_revocation_waits_for_a_start_under_the_permit(engine: Engine) -> None:
    """When the work starts, its permit is still in force."""
    _request_permit(engine, "issued")
    assert interleave(engine, _start_under_a_permit, MOVES_ORDER, _revoke) == [None, None]
    assert _trail(engine) == ["order-ups-1: scheduled -> in_progress", "permit: issued -> revoked"]


def test_an_order_does_not_start_while_its_permit_is_revoked(engine: Engine) -> None:
    _request_permit(engine, "issued")
    refusals = interleave(engine, _revoke, MOVES_PERMIT, _start_under_a_permit)
    assert refusals == [None, "maintenance_order.permit_required"]
    assert _trail(engine) == ["permit: issued -> revoked"]


def test_a_permit_is_not_issued_while_its_procedure_is_retired(engine: Engine) -> None:
    _request_permit(engine)
    refusals = interleave(engine, _retire, RETIRES, _issue)
    assert refusals == [None, "work_permit.procedure_no_longer_approved"]
    assert _statuses(engine, WorkPermit) == ["requested"]
    assert _trail(engine) == ["mop: approved -> retired"]


def test_a_retirement_waits_for_a_permit_being_issued(engine: Engine) -> None:
    """When the procedure is retired, the permit has been issued under it already."""
    _request_permit(engine)
    permit: list[str] = []

    def retire(session: Session) -> object:
        retired = _retire(session)
        permit.append(session.get_one(WorkPermit, "permit").status)
        return retired

    assert interleave(engine, _issue, MOVES_PERMIT, retire) == [None, None]
    assert permit == ["issued"]
    assert _trail(engine) == ["permit: requested -> issued", "mop: approved -> retired"]
