"""The three web views, executed by a real browser.

Every other frontend check in this suite reads the files rather than running
them. :mod:`tests.test_web` labels them so a browser will execute them, parses
each module with ``node --check``, and pins the board's action table to the
API's own state machine -- but nothing there evaluates a single line of the
page. Two defects walked straight through all of it and were caught by hand:
the board referenced an identifier it never declared and threw on its first
paint, and the board's mount carried the view's own grid class, so the header
and the columns were laid out beside each other instead of stacked.

This module opens the page automatically. A seeded demo database is served by
the real application over a real socket, Chromium loads the real pages, and
anything the browser reports -- an uncaught exception, a console error -- fails
the test. Console errors include the browser's own note about a request that
came back with an error status, so a view that asks for a URL the server does
not serve fails here too.

On top of that, each view is held to the figures the API returned, and that is
what catches the first defect: a view that throws is caught by the shell and
painted as an error message, so nothing reaches the browser as an uncaught
exception and only the missing content gives it away.

What this does not do is judge appearance. It asserts that the board's columns
are laid out as columns and that the counts on screen are the API's own; it
says nothing about spacing, colour, or whether the result looks good.

The tests are marked ``browser`` and left out of the default run (see
``addopts`` in ``pyproject.toml``): they need the Chromium that
``playwright install`` downloads, which is not something a plain
``pip install -e ".[dev]"`` should imply. Run them with ``pytest -m browser``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import httpx
import pytest

from cfm.config import Settings
from cfm.demo import SEED_ADMIN, SEED_ENGINEER, SEED_REVIEWER, SEED_VIEWER, seed_demo
from cfm.main import create_app
from cfm.web import WEB_DIR

from .conftest import serve

REQUIRE_BROWSER = os.environ.get("CFM_REQUIRE_BROWSER") == "1"
"""Set by the one CI job that exists to run this module.

Skipping is the right answer for a contributor who never installed the extra.
It is the wrong answer in a job whose only purpose is this check, where a skip
would report success without having run anything, so there the missing import
is raised instead.
"""

try:
    from playwright.sync_api import (
        Browser,
        ConsoleMessage,
        Error,
        Locator,
        Page,
        Request,
        Route,
        sync_playwright,
    )
except ImportError:  # pragma: no cover - the browser extra is optional
    if REQUIRE_BROWSER:
        raise
    pytest.skip(
        "playwright is not installed; install the 'browser' extra to run the browser smoke",
        allow_module_level=True,
    )

pytestmark = pytest.mark.browser

TOKEN_KEY = "cfm.api-token"  # noqa: S105 - the storage key, not a secret
"""Where ``api.js`` keeps the token; the coupling is asserted below."""

VIEW_ROOTS = {"tree": "tree-root", "board": "board-root", "audit": "audit-root"}
"""The element each view paints into, keyed by its route."""

VIEW_LANDMARKS = {
    "tree": "#tree-root details > summary",
    "board": "#board-root .board-root > section.column",
    "audit": "#audit-root .timeline > li.entry",
}
"""Something only a view that actually rendered its data can produce."""

DRAFT_ORDER = "PDU thermal scan"
"""A seeded order left in ``draft``, so ``Schedule`` is offered and needs no note."""

SCHEDULED_ORDER = "Quarterly UPS inspection"
"""A seeded order left in ``scheduled``, with one permit that the engineer requested."""

IN_PROGRESS_ORDER = "Replace failed fan module"
"""A seeded order in ``in_progress`` whose one permit is issued."""

DONE_ORDER = "Annual chiller service"
"""A seeded order in ``done`` whose one permit was issued and then closed."""

DONE_ORDER_PERMIT = "Annual service of chiller 1 with the unit isolated."
"""The scope of that permit."""

TYPED_VALUE = "typed-into-the-token-field"
"""What a test types into the token field. It is the token of no user."""

VIEWPORT = {"width": 1280, "height": 900}
"""Wide enough for the board's five columns to sit side by side."""

RENDER_TIMEOUT_MS = 15_000
"""Milliseconds a view gets to paint before the test gives up on it."""


# --------------------------------------------------------------------------
# A demo installation, served on a real port
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Demo:
    """A served demo installation: where it is, who may talk to it, what they find."""

    base_url: str
    tokens: dict[str, str]
    counts: dict[str, int]


@pytest.fixture(scope="session")
def chromium() -> Iterator[Browser]:
    """One browser for the whole module; each test still gets a clean context."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def demo(tmp_path: Path) -> Iterator[Demo]:
    """A freshly seeded demo database, served by the real application.

    ``seed_demo`` hands back the plaintext token secrets it minted -- the only
    time they exist outside a hash -- which is how a test reaches the seeded
    API as a named crew member without inventing fixtures of its own. The audit
    figure is what the API tells the engineer, not the rows in the table: the
    entries about accounts are for administrators.
    """
    database_url = f"sqlite:///{(tmp_path / 'browser-smoke.db').as_posix()}"
    seeded = seed_demo(database_url)
    application = create_app(
        Settings(
            database_url=database_url,
            docs_enabled=False,
            evidence_dir=tmp_path / "evidence",
        )
    )
    with serve(application) as base_url:
        trail = httpx.get(
            f"{base_url}/api/v1/audit-entries",
            headers={"Authorization": f"Bearer {seeded.tokens[SEED_ENGINEER]}"},
        )
        counts = seeded.counts | {"audit_entries": trail.json()["total"]}
        yield Demo(base_url=base_url, tokens=seeded.tokens, counts=counts)


# --------------------------------------------------------------------------
# A page, and everything the browser said about it
# --------------------------------------------------------------------------


@dataclass
class Screen:
    """A loaded page together with every complaint the browser made about it.

    ``requested`` holds the address of every request the page made, its own
    document included.
    """

    page: Page
    uncaught: list[str] = field(default_factory=list)
    logged: list[str] = field(default_factory=list)
    requested: list[str] = field(default_factory=list)

    def assert_browser_stayed_quiet(self) -> None:
        """No uncaught exception and nothing logged as an error. The whole point."""
        assert self.uncaught == [], f"the page threw: {'; '.join(self.uncaught)}"
        assert self.logged == [], f"the page logged errors: {'; '.join(self.logged)}"


def wait_for_view(page: Page, view: str) -> None:
    """Block until the view has replaced its ``Loading...`` placeholder.

    ``aria-busy`` alone is not a signal: it reads ``false`` in the markup
    before the first render starts. The pair -- not busy, and something
    painted -- is only true once a render has finished, whether it finished
    with content or with an error message.
    """
    page.wait_for_function(
        """(rootId) => {
             const root = document.getElementById(rootId);
             return root !== null
               && root.getAttribute("aria-busy") === "false"
               && root.childElementCount > 0;
           }""",
        arg=VIEW_ROOTS[view],
        timeout=RENDER_TIMEOUT_MS,
    )


@contextmanager
def open_page(
    browser: Browser,
    demo: Demo,
    *,
    view: str,
    token: str | None = None,
    config: Callable[[Route], None] | None = None,
) -> Iterator[Screen]:
    """Load one view in a clean browser context, watching for browser complaints.

    ``token`` is written to storage before the first document runs, so the
    page's first paint is the authenticated one -- the path a returning
    operator takes, and the one both known defects appeared on. Pass ``None``
    to load the page with no token at all.

    ``config`` answers the page's request for ``config.json`` in place of the
    server. Such a page may never paint a view, so the caller waits for what
    it expects.
    """
    context = browser.new_context(viewport=VIEWPORT)
    # A missing element means the page is broken, not that the machine is
    # slow: fail on the same clock the renders are given rather than on
    # Playwright's much longer default.
    context.set_default_timeout(RENDER_TIMEOUT_MS)
    try:
        if token is not None:
            context.add_init_script(
                f"window.localStorage.setItem({json.dumps(TOKEN_KEY)}, {json.dumps(token)});"
            )
        page = context.new_page()
        screen = Screen(page=page)

        def record_uncaught(error: Error) -> None:
            screen.uncaught.append(f"{error.name}: {error.message}")

        def record_console(message: ConsoleMessage) -> None:
            if message.type == "error":
                screen.logged.append(message.text)

        def record_request(request: Request) -> None:
            screen.requested.append(request.url)

        page.on("pageerror", record_uncaught)
        page.on("console", record_console)
        page.on("request", record_request)
        if config is not None:
            page.route("**/ui/config.json", config)
        page.goto(f"{demo.base_url}/ui/#/{view}", wait_until="load")
        if config is None:
            wait_for_view(page, view)
        yield screen
    finally:
        context.close()


def column(page: Page, status: str) -> Locator:
    """The board column for one workflow status, found by its heading."""
    return page.locator("section.column").filter(has=page.locator(f"#column-{status}"))


def api(demo: Demo, user: str) -> httpx.Client:
    """A client of the served API with the token of one seeded user."""
    return httpx.Client(
        base_url=f"{demo.base_url}/api/v1",
        headers={"Authorization": f"Bearer {demo.tokens[user]}"},
    )


def order_id(client: httpx.Client, title: str) -> str:
    """The id of the seeded order with this title, read over the API."""
    orders = client.get("/maintenance-orders", params={"limit": 200}).json()["items"]
    (order,) = [item for item in orders if item["title"] == title]
    return str(order["id"])


def permit_id(client: httpx.Client, title: str) -> str:
    """The id of the one permit of the seeded order with this title."""
    listed = client.get("/work-permits", params={"order_id": order_id(client, title)})
    (permit,) = listed.json()["items"]
    return str(permit["id"])


def refuse(route: Route) -> None:
    """Answer a request with 503, as a server that cannot give the file would."""
    route.fulfill(status=503)


PERMIT_READS = re.compile(r"/work-permits\?")
"""The requests that read permits: a request for a new one has no query."""

CARD_STATE = """(node) => ({
  busy: node.getAttribute("aria-busy"),
  on: [...node.querySelectorAll("button, textarea")].filter((control) => !control.disabled).length,
  focus: node.contains(document.activeElement),
})"""
"""Whether a card is busy, how many of its controls are on, and whether it has the focus."""


def watch_submissions(page: Page) -> None:
    """Have the page note, for each form it is asked to send, whether a script took it.

    A form that no script takes is sent by the browser itself. The listener
    sits on the window, so it runs after the listeners of the form.
    """
    page.evaluate(
        """() => {
             window.taken = [];
             window.addEventListener("submit", (event) => {
               window.taken.push(event.defaultPrevented);
             });
           }"""
    )


def send_token_form(page: Page, value: str) -> None:
    """Type a value into the token field and send the form: with Enter, then the button."""
    page.fill("#token-input", value)
    page.press("#token-input", "Enter")
    page.click("#token-form button[type='submit']")


def assert_no_address_holds(screen: Screen, value: str) -> None:
    """Neither the address of the page nor that of any request names the token."""
    for address in [screen.page.url, *screen.requested]:
        assert "token=" not in address, address
        assert value not in address, address


def api_summary(view: str, counts: dict[str, int]) -> str:
    """The sentence each view prints from the API's own totals."""
    return {
        "tree": f"{counts['locations']} locations and {counts['assets']} assets",
        "board": f"{counts['maintenance_orders']} maintenance orders",
        "audit": f"of {counts['audit_entries']} entries",
    }[view]


# --------------------------------------------------------------------------
# The views
# --------------------------------------------------------------------------


def test_the_token_key_seeded_here_is_the_one_the_page_reads() -> None:
    """This module writes the token straight into storage; keep that honest.

    If ``api.js`` ever renames the key, every test below would load an
    unauthenticated page and assert against an empty one. Fail here instead.
    """
    source = (WEB_DIR / "api.js").read_text(encoding="utf-8")
    assert f'const TOKEN_KEY = "{TOKEN_KEY}"' in source


@pytest.mark.parametrize("view", ["tree", "board", "audit"])
def test_each_view_paints_with_the_browser_reporting_nothing(
    chromium: Browser, demo: Demo, view: str
) -> None:
    """Load each view with an engineer's token and hold it to three things.

    Nothing thrown, nothing logged, and the API's own figures on screen. The
    last one carries the weight: a view that throws is caught by the shell and
    painted as an error message, so the browser stays silent and only the
    missing content gives it away.
    """
    with open_page(chromium, demo, view=view, token=demo.tokens[SEED_ENGINEER]) as screen:
        screen.assert_browser_stayed_quiet()
        root = screen.page.locator(f"#{VIEW_ROOTS[view]}")
        painted = root.inner_text()
        assert root.locator(".level-error").count() == 0, painted
        assert api_summary(view, demo.counts) in painted
        assert screen.page.locator(VIEW_LANDMARKS[view]).count() > 0, painted
        # /me answered, so the page knows whose token this is.
        assert "role engineer" in screen.page.locator("#identity").inner_text()


def test_a_viewer_is_offered_no_actions_and_told_why(chromium: Browser, demo: Demo) -> None:
    """The board reads for everyone and offers buttons only to a role that may write."""
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_VIEWER]) as screen:
        screen.assert_browser_stayed_quiet()
        board = screen.page.locator("#board-root")
        assert board.locator("article.card").count() > 0, "the viewer sees no orders at all"
        assert board.locator(".card__actions").count() == 0
        assert board.locator("button").count() == 0
        painted = board.inner_text()
        assert "This token may read but not write" in painted
        assert "the API would refuse every workflow action with 403" in painted
        assert "may read only" in screen.page.locator("#identity").inner_text()


def test_the_board_shows_the_permits_of_an_order(chromium: Browser, demo: Demo) -> None:
    """A viewer reads the permit of an order with its status, and gets no button."""
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_VIEWER]) as screen:
        board = screen.page.locator("#board-root")
        permits = board.locator("article.card", has_text=DONE_ORDER).locator(".permit")
        assert permits.count() == 1
        shown = permits.text_content() or ""
        assert DONE_ORDER_PERMIT in shown
        assert f"Requested by {SEED_ENGINEER}" in shown
        assert f"issued by {SEED_REVIEWER}" in shown
        assert permits.locator(".badge").text_content() == "closed"
        assert board.locator("button").count() == 0
        screen.assert_browser_stayed_quiet()


def test_a_refused_start_leads_to_a_permit_that_another_user_issues(
    chromium: Browser, demo: Demo
) -> None:
    """Start is refused, the permit is requested, a second user issues it, the order starts.

    The permit is closed at the end, with its note.

    The order is the seeded draft, scheduled here first, so it has no permit.
    The first user is offered the withdrawal and not the issue. The second
    user is offered the issue and not the withdrawal.
    """
    scope = "Thermal scan of the PDU with its covers removed."

    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        card = screen.page.locator("article.card", has_text=DRAFT_ORDER)
        card.get_by_role("button", name="Schedule", exact=True).click()
        card.locator(".message").filter(
            has_text="The API moved this order to scheduled."
        ).wait_for()
        assert card.locator(".permit").count() == 0
        card.get_by_role("button", name="Start", exact=True).click()

        card.locator(".message").filter(
            has_text="this order needs an issued work permit"
        ).wait_for()
        assert "maintenance_order.permit_required" in card.inner_text()
        field = card.get_by_label("Scope")
        field.wait_for()
        assert field.evaluate("(node) => node === document.activeElement")

        field.fill(scope)
        card.get_by_role("button", name="Confirm Request permit", exact=True).click()
        permit = card.locator(".permit", has_text=scope)
        permit.locator(".badge", has_text="requested").wait_for()
        assert f"Requested by {SEED_ENGINEER}" in (permit.text_content() or "")
        assert permit.get_by_role("button", name="Withdraw permit", exact=True).count() == 1
        assert permit.get_by_role("button", name="Issue permit", exact=True).count() == 0
        assert permit.get_by_role("button", name="Decline permit", exact=True).count() == 0
        # The refused start is reported, not thrown. The browser's own note
        # about that request is the one thing it logged.
        assert screen.uncaught == [], screen.uncaught
        assert len(screen.logged) == 1, screen.logged
        assert "409 (Conflict)" in screen.logged[0]

    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_REVIEWER]) as screen:
        card = screen.page.locator("article.card", has_text=DRAFT_ORDER)
        permit = card.locator(".permit", has_text=scope)
        assert permit.get_by_role("button", name="Withdraw permit", exact=True).count() == 0
        assert permit.get_by_role("button", name="Decline permit", exact=True).count() == 1
        permit.get_by_role("button", name="Issue permit", exact=True).click()
        permit.locator(".badge", has_text="issued").wait_for()
        assert f"issued by {SEED_REVIEWER}" in (permit.text_content() or "")
        screen.assert_browser_stayed_quiet()

    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        page.locator("article.card", has_text=DRAFT_ORDER).get_by_role(
            "button", name="Start", exact=True
        ).click()
        moved = column(page, "in_progress").locator("article.card", has_text=DRAFT_ORDER)
        moved.locator(".message").filter(
            has_text="The API moved this order to in_progress."
        ).wait_for()
        permit = moved.locator(".permit", has_text=scope)
        permit.locator(".badge", has_text="issued").wait_for()

        permit.get_by_role("button", name="Close permit", exact=True).click()
        permit.get_by_label("Completion note").fill("Scan finished and the covers are back on.")
        permit.get_by_role("button", name="Confirm Close permit", exact=True).click()
        permit.locator(".badge", has_text="closed").wait_for()
        assert "Scan finished and the covers are back on." in (permit.text_content() or "")
        screen.assert_browser_stayed_quiet()


def test_a_requester_withdraws_a_permit_with_a_reason(chromium: Browser, demo: Demo) -> None:
    """The request needs no refused start, and the withdrawal takes its reason."""
    scope = "Battery string checks with the UPS on bypass."
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        card = screen.page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.get_by_role("button", name="Request permit", exact=True).click()
        card.get_by_label("Scope").fill(scope)
        card.get_by_role("button", name="Confirm Request permit", exact=True).click()

        permit = card.locator(".permit", has_text=scope)
        permit.get_by_role("button", name="Withdraw permit", exact=True).click()
        permit.get_by_label("Reason").fill("Requested for the wrong day.")
        permit.get_by_role("button", name="Confirm Withdraw permit", exact=True).click()

        permit.locator(".badge", has_text="withdrawn").wait_for()
        assert "Requested for the wrong day." in (permit.text_content() or "")
        assert permit.locator("button").count() == 0
        screen.assert_browser_stayed_quiet()


def test_another_user_declines_a_request_and_revokes_a_permit(
    chromium: Browser, demo: Demo
) -> None:
    """Decline takes a reason. Revoke goes without one."""
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_REVIEWER]) as screen:
        page = screen.page
        requested = page.locator("article.card", has_text=SCHEDULED_ORDER).locator(".permit")
        requested.get_by_role("button", name="Decline permit", exact=True).click()
        requested.get_by_label("Reason").fill("The transfer test needs a second engineer.")
        requested.get_by_role("button", name="Confirm Decline permit", exact=True).click()
        requested.locator(".badge", has_text="declined").wait_for()
        assert requested.locator("button").count() == 0

        issued = page.locator("article.card", has_text=IN_PROGRESS_ORDER).locator(".permit")
        issued.get_by_role("button", name="Revoke permit", exact=True).click()
        issued.get_by_role("button", name="Confirm Revoke permit", exact=True).click()
        issued.locator(".badge", has_text="revoked").wait_for()
        assert issued.locator("button").count() == 0
        screen.assert_browser_stayed_quiet()


def test_a_refused_start_with_a_request_pending_opens_no_form(
    chromium: Browser, demo: Demo
) -> None:
    """The seeded scheduled order has a requested permit, so the card says to wait for it."""
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        card = screen.page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.get_by_role("button", name="Start", exact=True).click()
        message = card.locator(".message").filter(has_text="this order needs an issued work permit")
        message.wait_for()
        shown = message.inner_text()
        assert "A permit of this order is requested and not issued yet." in shown
        assert "maintenance_order.permit_required" in shown
        assert card.get_by_label("Scope").count() == 0
        assert card.locator("form").count() == 0
        assert card.locator(".permit").count() == 1
        assert screen.uncaught == [], screen.uncaught
        assert len(screen.logged) == 1, screen.logged
        assert "409 (Conflict)" in screen.logged[0]


def test_a_start_shows_the_permit_that_another_user_issued_meanwhile(
    chromium: Browser, demo: Demo
) -> None:
    """The permit is issued over the API behind an open page, which is not reloaded.

    The start then succeeds, and the card shows the permit as the API has it.
    """
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.locator(".permit .badge", has_text="requested").wait_for()
        with api(demo, SEED_REVIEWER) as client:
            issued = client.post(f"/work-permits/{permit_id(client, SCHEDULED_ORDER)}/issue")
        assert issued.status_code == 200, issued.text

        card.get_by_role("button", name="Start", exact=True).click()
        moved = column(page, "in_progress").locator("article.card", has_text=SCHEDULED_ORDER)
        moved.locator(".message").filter(
            has_text="The API moved this order to in_progress."
        ).wait_for()
        permit = moved.locator(".permit")
        assert permit.locator(".badge").text_content() == "issued"
        assert f"issued by {SEED_REVIEWER}" in (permit.text_content() or "")
        assert permit.get_by_role("button", name="Close permit", exact=True).count() == 1
        assert permit.get_by_role("button", name="Withdraw permit", exact=True).count() == 0
        screen.assert_browser_stayed_quiet()


def test_a_refusal_shows_what_another_user_changed_meanwhile(chromium: Browser, demo: Demo) -> None:
    """A permit is revoked and an order cancelled over the API behind an open page.

    The page is not reloaded. Each step that the API then refuses leaves its
    card as the API has it: the permit revoked, the order in ``cancelled``.
    """
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        card = page.locator("article.card", has_text=IN_PROGRESS_ORDER)
        permit = card.locator(".permit")
        permit.locator(".badge", has_text="issued").wait_for()
        with api(demo, SEED_REVIEWER) as client:
            revoked = client.post(
                f"/work-permits/{permit_id(client, IN_PROGRESS_ORDER)}/revoke", json={}
            )
            cancelled = client.post(
                f"/maintenance-orders/{order_id(client, DRAFT_ORDER)}/cancel", json={}
            )
        assert revoked.status_code == 200, revoked.text
        assert cancelled.status_code == 200, cancelled.text

        permit.get_by_role("button", name="Close permit", exact=True).click()
        permit.get_by_label("Completion note").fill("Fan module replaced.")
        permit.get_by_role("button", name="Confirm Close permit", exact=True).click()
        card.locator(".message").filter(has_text="work_permit.invalid_transition").wait_for()
        assert permit.locator(".badge").text_content() == "revoked"
        assert permit.locator("button").count() == 0

        page.locator("article.card", has_text=DRAFT_ORDER).get_by_role(
            "button", name="Schedule", exact=True
        ).click()
        moved = column(page, "cancelled").locator("article.card", has_text=DRAFT_ORDER)
        moved.locator(".message").filter(has_text="maintenance_order.invalid_transition").wait_for()
        assert moved.locator("button").count() == 0
        assert column(page, "draft").locator("article.card", has_text=DRAFT_ORDER).count() == 0
        assert screen.uncaught == [], screen.uncaught
        assert len(screen.logged) == 2, screen.logged
        assert all("409 (Conflict)" in line for line in screen.logged)


def test_a_card_is_off_while_its_action_is_in_progress(chromium: Browser, demo: Demo) -> None:
    """The action is pressed twice with the keyboard and sent once.

    Its answer is held back, and then the read that follows it. The controls of
    the card are off all that time, and the focus is on the card: an element
    that is switched off or taken out of the page would leave it at the top.
    """
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        page.route("**/maintenance-orders/*/schedule", hold)
        page.route(PERMIT_READS, hold)
        card = page.locator("article.card", has_text=DRAFT_ORDER)
        card.get_by_role("button", name="Schedule", exact=True).focus()
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
        card.locator(".message", has_text="Sending schedule...").wait_for()
        off = {"busy": "true", "on": 0, "focus": True}
        assert card.evaluate(CARD_STATE) == off

        # The answer comes, and the card reads its permits.
        with page.expect_request(PERMIT_READS):
            held.pop(0).continue_()
        assert card.evaluate(CARD_STATE) == off

        held.pop(0).continue_()
        moved = column(page, "scheduled").locator("article.card", has_text=DRAFT_ORDER)
        moved.locator(".message", has_text="The API moved this order to scheduled.").wait_for()
        assert moved.evaluate(CARD_STATE) == {"busy": None, "on": 3, "focus": True}
        assert held == []
        assert len([url for url in screen.requested if url.endswith("/schedule")]) == 1
        screen.assert_browser_stayed_quiet()


def test_an_answer_does_not_disturb_what_is_written_on_another_card(
    chromium: Browser, demo: Demo
) -> None:
    """One card waits for its answer while the reader fills in the form of another."""
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        page.route("**/maintenance-orders/*/schedule", hold)
        page.locator("article.card", has_text=DRAFT_ORDER).get_by_role(
            "button", name="Schedule", exact=True
        ).click()
        other = page.locator("article.card", has_text=IN_PROGRESS_ORDER)
        other.get_by_role("button", name="Complete", exact=True).click()
        field = other.get_by_label("Completion notes")
        field.click()
        page.keyboard.type("The fan module")
        held.pop(0).continue_()
        column(page, "scheduled").locator("article.card", has_text=DRAFT_ORDER).wait_for()
        page.keyboard.type(" is replaced.")
        assert field.input_value() == "The fan module is replaced."
        screen.assert_browser_stayed_quiet()


def test_a_refusal_advises_nothing_that_is_already_done(chromium: Browser, demo: Demo) -> None:
    """A permit is issued between the refusal of a start and the read that follows it.

    The card shows the permit as issued, so it does not ask for one: it says
    that the action can be sent again, and then the order starts.
    """
    with api(demo, SEED_REVIEWER) as client:
        permit = permit_id(client, SCHEDULED_ORDER)

    def refuse_then_issue(route: Route) -> None:
        response = route.fetch()
        with api(demo, SEED_REVIEWER) as client:
            client.post(f"/work-permits/{permit}/issue").raise_for_status()
        route.fulfill(response=response)

    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        page.route("**/maintenance-orders/*/start", refuse_then_issue, times=1)
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.get_by_role("button", name="Start", exact=True).click()
        message = card.locator(".message", has_text="maintenance_order.permit_required")
        message.wait_for()
        assert card.locator(".permit .badge").text_content() == "issued"
        assert card.locator("form").count() == 0
        shown = message.inner_text()
        assert "Request the permit in the form below." not in shown
        assert "A permit of this order is issued now" in shown

        card.get_by_role("button", name="Start", exact=True).click()
        column(page, "in_progress").locator("article.card", has_text=SCHEDULED_ORDER).wait_for()
        assert screen.uncaught == [], screen.uncaught
        assert len(screen.logged) == 1, screen.logged
        assert "409 (Conflict)" in screen.logged[0]


def test_a_card_that_could_not_be_read_again_says_so_and_reads_again(
    chromium: Browser, demo: Demo
) -> None:
    """The reads after a refusal fail, twice, and then succeed.

    The refusal stays all the time. The notice stays until a read succeeds, and
    the focus stays on the card.
    """
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        page.route(PERMIT_READS, refuse)
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        refusal = card.locator(".message", has_text="maintenance_order.permit_required")
        notice = card.locator(".message", has_text="This card may be out of date")
        card.get_by_role("button", name="Start", exact=True).click()
        notice.wait_for()
        assert refusal.count() == 1
        assert card.evaluate(CARD_STATE)["focus"] is True

        again = card.get_by_role("button", name="Read again", exact=True)
        again.focus()
        with page.expect_response(PERMIT_READS):
            page.keyboard.press("Enter")
        again.wait_for()
        assert notice.count() == 1
        assert refusal.count() == 1
        assert card.evaluate(CARD_STATE)["focus"] is True

        page.unroute(PERMIT_READS)
        with api(demo, SEED_REVIEWER) as client:
            client.post(
                f"/work-permits/{permit_id(client, SCHEDULED_ORDER)}/issue"
            ).raise_for_status()
        again.focus()
        page.keyboard.press("Enter")
        notice.wait_for(state="detached")
        assert again.count() == 0
        assert "A permit of this order is issued now" in refusal.inner_text()
        assert card.locator(".permit .badge").text_content() == "issued"
        assert card.evaluate(CARD_STATE) == {"busy": None, "on": 5, "focus": True}
        assert screen.uncaught == [], screen.uncaught
        assert len(screen.logged) == 3, screen.logged


def test_a_rejected_token_raises_the_401_banner(chromium: Browser, demo: Demo) -> None:
    """A token the API refuses is reported as a 401 about the token itself.

    The token goes in through the form rather than through storage, so this
    also covers the path where an operator pastes one into a loaded page.
    """
    with open_page(chromium, demo, view="tree") as screen:
        page = screen.page
        page.fill("#token-input", "not-a-real-token")
        page.click("#token-form button[type='submit']")
        banner = page.locator("#banner")
        banner.wait_for(state="visible", timeout=RENDER_TIMEOUT_MS)
        reported = banner.inner_text()
        assert "Not authenticated (401)" in reported
        assert "the API rejected this token" in reported
        assert "auth.invalid_token" in reported
        # The refusal is reported, never thrown. The browser's own note about
        # the refused request is the only thing it logged.
        assert screen.uncaught == [], screen.uncaught
        assert all("401 (Unauthorized)" in line for line in screen.logged), screen.logged


def test_a_page_that_could_not_start_keeps_the_token_out_of_the_address(
    chromium: Browser, demo: Demo
) -> None:
    """The page cannot read its configuration, and the token form is sent all the same.

    A form that no script takes is sent by the browser: a GET to the address
    of the page, with the named fields in the query. A token sent that way
    stands in the address bar, in the history of the browser and in the access
    log of the server. So the form is sent with Enter and with the button, and
    nothing may leave the page.
    """
    with open_page(chromium, demo, view="tree", config=refuse) as screen:
        page = screen.page
        banner = page.locator("#banner")
        banner.wait_for(state="visible", timeout=RENDER_TIMEOUT_MS)
        assert "The frontend could not start" in banner.inner_text()

        watch_submissions(page)
        send_token_form(page, TYPED_VALUE)

        assert page.evaluate("() => window.taken") == [True, True]
        assert_no_address_holds(screen, TYPED_VALUE)
        # The document is the one that was loaded, so the field still has its value.
        assert page.input_value("#token-input") == TYPED_VALUE
        # The refused configuration is reported, never thrown. The browser's
        # own note about that request is the only thing it logged.
        assert screen.uncaught == [], screen.uncaught
        assert len(screen.logged) == 1, screen.logged
        assert "503" in screen.logged[0]


def test_a_page_that_is_still_starting_keeps_the_token_out_of_the_address(
    chromium: Browser, demo: Demo
) -> None:
    """The answer to the configuration is held back, and the form is sent meanwhile.

    Nothing leaves the page while it waits. Once the answer comes the page
    starts as on any other load, and with no token: what was sent before the
    start is not applied.
    """
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    with open_page(chromium, demo, view="tree", config=hold) as screen:
        page = screen.page
        watch_submissions(page)
        send_token_form(page, TYPED_VALUE)

        assert page.evaluate("() => window.taken") == [True, True]
        assert_no_address_holds(screen, TYPED_VALUE)

        (route,) = held
        route.continue_()
        wait_for_view(page, "tree")
        assert "API at" in page.locator("#app-version").inner_text()
        assert "No token entered" in page.locator("#identity").inner_text()
        assert_no_address_holds(screen, TYPED_VALUE)
        # With no token the page asks the API nothing, so the browser has
        # nothing to note.
        assert screen.uncaught == [], screen.uncaught
        assert screen.logged == [], screen.logged


def test_an_action_moves_an_order_and_the_trail_records_it(chromium: Browser, demo: Demo) -> None:
    """The whole loop the manual pass walked: click, move, and find it in the trail."""
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        assert column(page, "draft").locator("article.card", has_text=DRAFT_ORDER).count() == 1

        page.locator("article.card", has_text=DRAFT_ORDER).get_by_role(
            "button", name="Schedule"
        ).click()

        moved = column(page, "scheduled").locator("article.card", has_text=DRAFT_ORDER)
        moved.locator(".message").filter(
            has_text="The API moved this order to scheduled."
        ).wait_for(timeout=RENDER_TIMEOUT_MS)
        assert column(page, "draft").locator("article.card", has_text=DRAFT_ORDER).count() == 0

        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        newest = page.locator("#audit-root .timeline > li.entry").first.inner_text()
        assert "status_changed" in newest
        assert "maintenance_order" in newest
        assert SEED_ENGINEER in newest
        trail = page.locator("#audit-root").inner_text()
        assert f"of {demo.counts['audit_entries'] + 1} entries" in trail
        screen.assert_browser_stayed_quiet()


def test_the_board_lays_its_columns_out_side_by_side(chromium: Browser, demo: Demo) -> None:
    """Regression guard for the mount that carried the board's own grid class.

    Two grids nested one inside the other put the board's header into one
    track and all of its columns into the next, so the board rendered as a
    narrow strip beside its own summary line. Nothing static could see it: the
    class was spelled correctly, every file parsed, and the page threw nothing.
    Geometry is the only witness.

    Three assertions, in the order a reader should think about them: the board
    owns the only grid on its way up to ``<main>`` (the defect itself), its
    header sits above its columns rather than beside them (what that defect
    looked like), and the columns really are laid out as columns (the wider
    regression of a board collapsing into one track on a desktop viewport).
    """
    with open_page(chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        grid = page.locator("#board-root > .board-root")

        nested_in = grid.evaluate(
            """(node) => {
                 const grids = [];
                 let parent = node.parentElement;
                 while (parent !== null) {
                   if (getComputedStyle(parent).display.includes("grid")) {
                     grids.push(parent.id || parent.className || parent.tagName);
                   }
                   if (parent.id === "main") {
                     break;
                   }
                   parent = parent.parentElement;
                 }
                 return grids;
               }"""
        )
        assert nested_in == [], f"the board grid is nested inside another grid: {nested_in}"

        header = page.locator("#board-root > div:not(.board-root)").bounding_box()
        columns = grid.bounding_box()
        assert header is not None and columns is not None
        assert header["y"] + header["height"] <= columns["y"] + 1, (
            f"the board's header is beside its columns, not above them: {header} {columns}"
        )

        tracks = str(grid.evaluate("(node) => getComputedStyle(node).gridTemplateColumns")).split()
        assert len(tracks) > 1, f"the board resolved to a single column track: {tracks}"
        offsets = grid.evaluate(
            """(node) => [...node.querySelectorAll(':scope > section.column')]
                 .map((column) => Math.round(column.getBoundingClientRect().left))"""
        )
        assert len(set(offsets)) > 1, f"every column starts at the same offset: {offsets}"
        screen.assert_browser_stayed_quiet()


# --------------------------------------------------------------------------
# The language of the page
# --------------------------------------------------------------------------

LANGUAGES = ("en", "es", "zh-Hans", "ar", "de", "hi", "th", "pl", "fr", "ru", "ja")
"""The languages of the page, in the order of its selector."""

LANGUAGE_NAMES = (
    "English",
    "Español",
    "简体中文",
    "العربية",
    "Deutsch",
    "हिन्दी",
    "ไทย",
    "Polski",
    "Français",
    "Русский",
    "日本語",
)
"""What the selector shows for each language, in its own script."""

LANGUAGE_KEY = "cfm.lang"
"""Where ``i18n.js`` keeps the choice of the reader; the coupling is asserted below."""

BROWSER_LANGUAGES = [
    ("es-MX", "es"),
    ("zh-TW", "zh-Hans"),
    ("ar-EG", "ar"),
    ("de-CH", "de"),
    ("hi-IN", "hi"),
    ("th-TH", "th"),
    ("pl-PL", "pl"),
    ("fr-CA", "fr"),
    ("ru-RU", "ru"),
    ("ja-JP", "ja"),
    ("pt-BR", "en"),
]
"""A language that a browser asks for, and the language that the page then shows."""

POLICY = (
    "default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'"
)
"""A strict content security policy. The page must give it nothing to report.

The application sets no policy of its own, so the tests add this one to the
document in report-only mode: nothing is blocked, and whatever a host with such
a policy would refuse is reported to the page. ``'unsafe-eval'`` is there for
the test driver alone, which evaluates its own waits as strings inside the
page. The page has no ``eval``, and :mod:`tests.test_web` holds it to that.

``form-action 'none'``: the browser may send no form of the page. A script
takes each one, and a form that a script takes is not checked against it.
"""

WATCH_POLICY = """
window.policyViolations = [];
document.addEventListener("securitypolicyviolation", (event) => {
  window.policyViolations.push(`${event.violatedDirective} ${event.blockedURI}`);
});
"""

MARKS = ("\u27e6", "\u27e7")
"""The two marks that wrap each sentence of the pseudo language."""

OWN_TEXT = """() => {
  const data = "bdi, [dir='auto'], [dir='ltr']:not(html), #language-select";
  const parts = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.parentElement.closest(data) === null) {
      parts.push(node.data);
    }
  }
  for (const name of ["title", "aria-label", "alt", "placeholder"]) {
    for (const node of document.querySelectorAll(`[${name}]`)) {
      parts.push(node.getAttribute(name));
    }
  }
  return parts.join("\\n");
}"""
"""What the page itself wrote: its text outside the elements that hold data."""

UNMARKED = """([open, close]) => {
  const data = "bdi, [dir='auto'], [dir='ltr']:not(html), #language-select";
  const letter = /\\p{L}/u;
  const problems = [];
  let depth = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.parentElement.closest(data) !== null) {
      continue;
    }
    for (const character of node.data) {
      if (character === open) {
        depth += 1;
      } else if (character === close) {
        depth -= 1;
      } else if (depth <= 0 && letter.test(character)) {
        problems.push(`text: ${node.data.trim()}`);
        break;
      }
    }
  }
  if (depth !== 0) {
    problems.push(`marks left open: ${depth}`);
  }
  for (const name of ["title", "aria-label", "alt", "placeholder"]) {
    for (const node of document.querySelectorAll(`[${name}]`)) {
      const value = node.getAttribute(name);
      if (!value.startsWith(open) || !value.endsWith(close)) {
        problems.push(`${name}: ${value}`);
      }
    }
  }
  return problems;
}"""
"""Every word on the page that is neither data nor inside the marks."""


def language_file(code: str) -> dict[str, str]:
    """The sentences of one language, as the page loads them."""
    path = WEB_DIR / "locales" / f"{code}.json"
    assert path.is_file(), f"the page has no file for the language {code}"
    loaded: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


@contextmanager
def open_in_language(
    browser: Browser,
    demo: Demo,
    *,
    view: str = "tree",
    token: str | None = None,
    query: str = "",
    stored: str | None = None,
    locale: str = "en-US",
    viewport: dict[str, int] | None = None,
    answers: dict[str, dict[str, str] | Callable[[Route], None]] | None = None,
    drawn: bool = True,
) -> Iterator[Screen]:
    """Load one view as a reader of one language, under the strict policy.

    ``query`` goes into the address, ``stored`` is the choice of an earlier
    visit and ``locale`` is the language of the browser. ``answers`` replaces
    the files that the page asks for, by the pattern of their address, with
    the sentences to give or with what answers the request. ``drawn`` says
    whether to wait for the view.
    """
    context = browser.new_context(viewport=viewport or VIEWPORT, locale=locale)
    context.set_default_timeout(RENDER_TIMEOUT_MS)
    try:
        script = WATCH_POLICY
        for key, value in ((TOKEN_KEY, token), (LANGUAGE_KEY, stored)):
            if value is not None:
                script += f"window.localStorage.setItem({json.dumps(key)}, {json.dumps(value)});"
        context.add_init_script(script)
        page = context.new_page()
        screen = Screen(page=page)

        def record_uncaught(error: Error) -> None:
            screen.uncaught.append(f"{error.name}: {error.message}")

        def record_console(message: ConsoleMessage) -> None:
            if message.type == "error":
                screen.logged.append(message.text)

        def is_the_document(address: str) -> bool:
            return address.split("#", maxsplit=1)[0].split("?", maxsplit=1)[0].endswith("/ui/")

        def with_policy(route: Route) -> None:
            response = route.fetch()
            headers = {**response.headers, "content-security-policy-report-only": POLICY}
            route.fulfill(response=response, headers=headers)

        def answer_with(body: dict[str, str]) -> Callable[[Route], None]:
            return lambda route: route.fulfill(json=body)

        page.on("pageerror", record_uncaught)
        page.on("console", record_console)
        page.route(is_the_document, with_policy)
        for pattern, body in (answers or {}).items():
            page.route(pattern, body if callable(body) else answer_with(body))
        page.goto(f"{demo.base_url}/ui/{query}#/{view}", wait_until="load")
        if drawn:
            wait_for_view(page, view)
        yield screen
    finally:
        context.close()


def stored_language(page: Page) -> str | None:
    """The choice that the page keeps for the next visit, if it keeps one."""
    stored: str | None = page.evaluate("(key) => window.localStorage.getItem(key)", LANGUAGE_KEY)
    return stored


def assert_language(page: Page, code: str) -> None:
    """The document, the selector and one sentence say which language is shown."""
    messages = language_file(code)
    html = page.locator("html")
    assert html.get_attribute("lang") == code
    assert html.get_attribute("dir") == ("rtl" if code == "ar" else "ltr")

    select = page.locator("#language-select")
    assert select.evaluate("(node) => node.tagName") == "SELECT"
    assert select.input_value() == code
    options = select.locator("option")
    assert options.evaluate_all("(nodes) => nodes.map((node) => node.value)") == list(LANGUAGES)
    assert options.evaluate_all("(nodes) => nodes.map((node) => node.lang)") == list(LANGUAGES)
    assert options.evaluate_all("(nodes) => nodes.map((node) => node.textContent)") == list(
        LANGUAGE_NAMES
    )

    # A visible label, with an icon that a screen reader passes over.
    label = page.locator("label[for='language-select']")
    assert label.is_visible()
    assert label.inner_text().strip() == messages["language.label"]
    assert label.locator("svg[aria-hidden='true']").count() == 1
    assert select.evaluate("(node) => node.labels.length") == 1

    assert page.locator("a[data-view='tree']").inner_text() == messages["nav.tree"]


def address_of(page: Page) -> str:
    """The address of the page, as the page itself has it at this moment."""
    return str(page.evaluate("() => window.location.href"))


NOTE = """(node) => ({
  hidden: node.hidden,
  drawn: window.getComputedStyle(node).display !== "none",
  text: node.textContent,
  height: node.getBoundingClientRect().height,
})"""
"""What the note next to the selector is, for a reader and for a screen reader."""


def assert_the_note_says(page: Page, sentence: str) -> None:
    """The note next to the selector holds one sentence, or nothing at all.

    It is a live region, and a screen reader announces what comes into a
    region that it already knows. So the note is in the page from the start
    and is never hidden. With nothing to say it is empty and takes no room.
    """
    note = page.locator("#language-note")
    assert note.count() == 1
    assert note.get_attribute("role") == "status"
    state = note.evaluate(NOTE)
    assert state["hidden"] is False
    assert state["drawn"] is True
    assert state["text"].strip() == sentence
    if sentence:
        assert note.is_visible()
        assert state["height"] > 0
    else:
        assert state["text"] == ""
        assert state["height"] == 0


def assert_nothing_reported(screen: Screen) -> None:
    """Nothing thrown, nothing logged, and nothing that the policy would refuse."""
    screen.assert_browser_stayed_quiet()
    assert screen.page.evaluate("() => window.policyViolations") == []


def english_left(page: Page, code: str) -> list[str]:
    """The English sentences that the page still shows in another language.

    A sentence is looked for by its parts between the placeholders. A part is
    passed over when it is short, or when the language keeps it as it is.
    """
    english = language_file("en")
    messages = language_file(code)
    shown = str(page.evaluate(OWN_TEXT))
    left = []
    for key, sentence in english.items():
        translated = messages.get(key, sentence)
        if translated == sentence:
            continue
        for part in re.split(r"\{[a-z_]+\}", sentence):
            text = part.strip()
            if len(text) >= 12 and text not in translated and text in shown:
                left.append(f"{key}: {text}")
    return left


def test_the_language_key_stored_here_is_the_one_the_page_reads() -> None:
    """This module writes the choice straight into storage; keep that honest."""
    source = (WEB_DIR / "i18n.js").read_text(encoding="utf-8")
    assert f'export const STORAGE_KEY = "{LANGUAGE_KEY}"' in source


@pytest.mark.parametrize("code", LANGUAGES)
def test_the_address_chooses_the_language_of_every_view(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """``?lang=`` gives the page in that language, and no view keeps an English sentence."""
    address = f"?lang={code}"
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(chromium, demo, token=engineer, query=address) as screen:
        page = screen.page
        assert_language(page, code)
        for view in VIEW_ROOTS:
            page.click(f"a[data-view='{view}']")
            wait_for_view(page, view)
            assert page.locator(VIEW_LANDMARKS[view]).count() > 0, view
            left = english_left(page, code)
            assert left == [], f"{view} still shows English: {left}"
        assert_nothing_reported(screen)


@pytest.mark.parametrize("code", LANGUAGES)
def test_a_choice_redraws_the_page_in_place_and_survives_a_reload(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """The selector changes every text without a reload and keeps what the reader had."""
    # A language without its file cannot be chosen: say so at once, not after a wait.
    language_file(code)
    with open_in_language(chromium, demo, token=demo.tokens[SEED_ENGINEER]) as screen:
        page = screen.page
        page.evaluate("() => { window.neverReloaded = true; }")
        asset = page.locator("#tree-root .asset-button").first
        asset.click()
        chosen = asset.locator(".node-name").inner_text()
        page.fill("#token-input", "typed and not sent")

        page.select_option("#language-select", code)
        page.wait_for_function("(code) => document.documentElement.lang === code", arg=code)
        assert_language(page, code)
        assert page.evaluate("() => window.neverReloaded") is True
        assert page.input_value("#token-input") == "typed and not sent"
        assert asset.get_attribute("aria-pressed") == "true"
        assert chosen in page.locator("#asset-detail h3").inner_text()
        assert english_left(page, code) == []
        if code != "en":
            assert stored_language(page) == code

        page.reload(wait_until="load")
        wait_for_view(page, "tree")
        assert_language(page, code)
        assert_nothing_reported(screen)


def answer(status: int, body: str) -> Callable[[Route], None]:
    """Give a request this status and this body, declared as JSON."""
    return lambda route: route.fulfill(status=status, content_type="application/json", body=body)


UNREADABLE: dict[str, Callable[[Route], None]] = {
    "missing": answer(404, '{"detail": "Not Found"}'),
    "refused": answer(503, "Service Unavailable"),
    "not JSON": answer(200, "<html>a page of the proxy</html>"),
    "not sentences": answer(200, "null"),
    "an error object": answer(200, '{"error": "not found"}'),
    "an empty object": answer(200, "{}"),
    "a failed request": lambda route: route.abort(),
}
"""The ways in which a language file cannot be read, each by what answers the request."""

SELECTOR_SHOWS = "(code) => document.getElementById('language-select').value === code"
"""Whether the selector shows one language."""

DOCUMENT_IS_IN = "(code) => document.documentElement.lang === code"
"""Whether the document is in one language."""


@pytest.mark.parametrize("unreadable", list(UNREADABLE.values()), ids=list(UNREADABLE))
def test_a_language_whose_file_cannot_be_read_leaves_the_language_in_use_and_says_so(
    chromium: Browser, demo: Demo, unreadable: Callable[[Route], None]
) -> None:
    """The address names Spanish, the reader chooses German, and its file cannot be read.

    The page stays in Spanish, says so in Spanish next to the selector, puts
    the selector back, keeps nothing and asks for the file again at the next
    choice. The address still names Spanish, so a reload gives Spanish. Once
    the file can be read the page is in German, the sentence is gone, the
    choice is kept and the address names no language.
    """
    asked: list[str] = []
    readable: list[bool] = []

    def german(route: Route) -> None:
        asked.append(route.request.url)
        if readable:
            route.continue_()
        else:
            unreadable(route)

    answers: dict[str, dict[str, str] | Callable[[Route], None]] = {"**/ui/locales/de.json": german}
    with open_in_language(chromium, demo, query="?lang=es", answers=answers) as screen:
        page = screen.page
        spanish = language_file("es")
        assert_language(page, "es")
        assert_the_note_says(page, "")

        for times in (1, 2):
            page.select_option("#language-select", "de")
            # The selector goes back to Spanish once the file has failed to load.
            page.wait_for_function(SELECTOR_SHOWS, arg="es")
            assert len(asked) == times, asked
            assert_language(page, "es")
            assert page.locator("label[for='token-input']").inner_text() == spanish["token.label"]
            assert_the_note_says(page, spanish["language.unavailable"])
            assert stored_language(page) is None
            assert "lang=es" in address_of(page)

        # The choice did not work, so the address chooses as it did before.
        page.reload(wait_until="load")
        wait_for_view(page, "tree")
        assert len(asked) == 2, asked
        assert_language(page, "es")
        assert_the_note_says(page, "")
        assert stored_language(page) is None

        readable.append(True)
        page.select_option("#language-select", "de")
        page.wait_for_function(DOCUMENT_IS_IN, arg="de")
        assert len(asked) == 3, asked
        assert_language(page, "de")
        assert_the_note_says(page, "")
        assert stored_language(page) == "de"
        assert "lang=" not in address_of(page)
        assert screen.uncaught == [], screen.uncaught
        assert page.evaluate("() => window.policyViolations") == []


@pytest.mark.parametrize(
    ("query", "stored"), [("?lang=de", None), ("", "de")], ids=["the address", "the stored choice"]
)
def test_a_language_that_cannot_be_read_as_the_page_starts_gives_english_and_says_so(
    chromium: Browser, demo: Demo, query: str, stored: str | None
) -> None:
    """The address or an earlier visit names German, and the German file cannot be read.

    The page starts in English with the sentence in English, and keeps nothing
    new. A language that loads takes the sentence away.
    """
    answers: dict[str, dict[str, str] | Callable[[Route], None]] = {
        "**/ui/locales/de.json": UNREADABLE["missing"]
    }
    with open_in_language(chromium, demo, query=query, stored=stored, answers=answers) as screen:
        page = screen.page
        assert_language(page, "en")
        assert_the_note_says(page, language_file("en")["language.unavailable"])
        assert stored_language(page) == stored

        page.select_option("#language-select", "es")
        page.wait_for_function(DOCUMENT_IS_IN, arg="es")
        assert "lang=" not in address_of(page)
        assert_language(page, "es")
        assert_the_note_says(page, "")
        assert stored_language(page) == "es"
        assert screen.uncaught == [], screen.uncaught
        assert page.evaluate("() => window.policyViolations") == []


TEXT_NOT_LOADED = "The text of the page could not be loaded. Reload the page."
"""What the page says when it cannot read its English sentences."""

CONTROLS_SWITCHED_ON = """() => {
  const controls = document.querySelectorAll("a[href], button, input, select, textarea");
  return Array.from(controls)
    .filter((node) => node.checkVisibility() && node.disabled !== true)
    .map((node) => node.id || node.getAttribute("data-view") || node.className || node.tagName);
}"""
"""The controls that a reader can see and use."""


@pytest.mark.parametrize("unreadable", list(UNREADABLE.values()), ids=list(UNREADABLE))
def test_english_that_cannot_be_read_asks_for_a_reload_and_switches_the_page_off(
    chromium: Browser, demo: Demo, unreadable: Callable[[Route], None]
) -> None:
    """One sentence, no name of an entry, no control to use; a reload brings the page back.

    The address names Arabic, and the page keeps to what its markup says:
    English, left to right, and a selector with no language to choose.
    """
    answers: dict[str, dict[str, str] | Callable[[Route], None]] = {
        "**/ui/locales/en.json": unreadable
    }
    with open_in_language(chromium, demo, query="?lang=ar", answers=answers, drawn=False) as screen:
        page = screen.page
        banner = page.locator("#banner")
        banner.wait_for(state="visible")
        assert banner.inner_text().strip() == TEXT_NOT_LOADED

        shown = page.locator("body").inner_text()
        assert [key for key in language_file("en") if key in shown] == []
        assert page.evaluate(CONTROLS_SWITCHED_ON) == []
        assert page.locator("#language-select").is_disabled()
        assert page.locator("#language-select option").count() == 0
        assert page.locator("#token-input").is_disabled()
        assert page.locator("section.view:visible").count() == 0
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.locator("html").get_attribute("dir") in (None, "ltr")
        assert stored_language(page) is None
        assert screen.uncaught == [], screen.uncaught

        # Nothing is kept, so a reload asks for the file again.
        page.unroute("**/ui/locales/en.json")
        page.reload(wait_until="load")
        wait_for_view(page, "tree")
        assert_language(page, "ar")
        assert page.locator("#banner").is_hidden()
        assert page.locator("#language-select").is_enabled()
        assert page.locator("#token-input").is_enabled()
        switched_on = page.evaluate(CONTROLS_SWITCHED_ON)
        assert {"language-select", "token-input", "token-forget", "tree", "board", "audit"} <= set(
            switched_on
        )
        assert screen.uncaught == []


def test_nothing_can_be_used_until_the_english_text_has_arrived(
    chromium: Browser, demo: Demo
) -> None:
    """The answer with the English sentences is held back, and the page waits for it.

    Until it comes no control is on, the selector has no language to choose,
    no view is drawn and the browser has nothing to report. Then the page is
    drawn in English, with its controls on.
    """
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    answers: dict[str, dict[str, str] | Callable[[Route], None]] = {"**/ui/locales/en.json": hold}
    with open_in_language(chromium, demo, answers=answers, drawn=False) as screen:
        page = screen.page
        for _ in range(RENDER_TIMEOUT_MS // 50):
            if held:
                break
            page.wait_for_timeout(50)
        (route,) = held

        assert page.evaluate(CONTROLS_SWITCHED_ON) == []
        assert page.locator("#language-select").is_disabled()
        assert page.locator("#language-select option").count() == 0
        assert page.locator("#token-input").is_disabled()
        assert page.locator("section.view:visible").count() == 0
        assert page.locator("#banner").is_hidden()
        assert stored_language(page) is None
        assert_nothing_reported(screen)

        route.continue_()
        wait_for_view(page, "tree")
        assert_language(page, "en")
        assert page.locator("#banner").is_hidden()
        assert_the_note_says(page, "")
        assert page.locator("#language-select").is_enabled()
        assert page.locator("#token-input").is_enabled()
        switched_on = page.evaluate(CONTROLS_SWITCHED_ON)
        assert {"language-select", "token-input", "token-forget", "tree", "board", "audit"} <= set(
            switched_on
        )
        assert stored_language(page) is None
        assert_nothing_reported(screen)


def test_a_page_whose_scripts_do_not_run_offers_nothing_to_use(
    chromium: Browser, demo: Demo
) -> None:
    """The markup is the safe state, and a script switches the page on.

    The browser runs no script here, as for a page whose scripts never load.
    No control is on, no tab and no view is drawn, and nothing is stored.
    """
    context = chromium.new_context(viewport=VIEWPORT, java_script_enabled=False)
    context.set_default_timeout(RENDER_TIMEOUT_MS)
    try:
        page = context.new_page()
        page.goto(f"{demo.base_url}/ui/?lang=es#/board", wait_until="load")

        controls = page.locator("button, input, select, textarea")
        assert controls.count() >= 4
        assert (
            controls.evaluate_all("(nodes) => nodes.filter((node) => !node.disabled).length") == 0
        )
        assert page.evaluate(CONTROLS_SWITCHED_ON) == []
        assert page.locator("#language-select option").count() == 0
        assert page.locator("a.skip-link").is_hidden()
        assert page.locator("nav.tabs").is_hidden()
        assert page.locator("a:visible").count() == 0
        assert page.locator("section.view").count() == len(VIEW_ROOTS)
        assert page.locator("section.view:visible").count() == 0
        assert page.locator("#banner").is_hidden()
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.evaluate("() => window.localStorage.length") == 0
    finally:
        context.close()


def test_a_file_that_arrives_late_does_not_replace_a_later_choice(
    chromium: Browser, demo: Demo
) -> None:
    """The reader chooses German and, while its file is on its way, Spanish.

    The German file is held back and arrives once the page is in Spanish. The
    page is and stays in Spanish: the document, a label and the selector. It
    keeps Spanish for the next visit, says nothing next to the selector, and
    the browser has nothing to report.
    """
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    answers: dict[str, dict[str, str] | Callable[[Route], None]] = {"**/ui/locales/de.json": hold}
    with open_in_language(chromium, demo, answers=answers) as screen:
        page = screen.page
        spanish = language_file("es")
        assert_language(page, "en")

        page.select_option("#language-select", "de")
        for _ in range(RENDER_TIMEOUT_MS // 50):
            if held:
                break
            page.wait_for_timeout(50)
        (route,) = held
        page.select_option("#language-select", "es")
        page.wait_for_function(DOCUMENT_IS_IN, arg="es")
        assert_language(page, "es")

        with page.expect_response("**/ui/locales/de.json") as late:
            route.continue_()
        late.value.finished()
        # The answer is there. Give the page the time to take it, were it to.
        page.wait_for_timeout(500)

        assert_language(page, "es")
        assert page.locator("label[for='token-input']").inner_text() == spanish["token.label"]
        assert stored_language(page) == "es"
        assert_the_note_says(page, "")
        assert_nothing_reported(screen)


@pytest.mark.parametrize("code", LANGUAGES)
def test_the_address_wins_over_the_stored_choice(chromium: Browser, demo: Demo, code: str) -> None:
    """The address chooses for this visit, and leaves the stored choice as it was."""
    stored = "de" if code == "en" else "en"
    address = f"?lang={code}"
    with open_in_language(chromium, demo, query=address, stored=stored, locale="th-TH") as screen:
        assert_language(screen.page, code)
        assert stored_language(screen.page) == stored
        assert_nothing_reported(screen)


def test_the_stored_choice_wins_over_the_language_of_the_browser(
    chromium: Browser, demo: Demo
) -> None:
    with open_in_language(chromium, demo, stored="en", locale="de-CH") as screen:
        assert_language(screen.page, "en")
        assert_nothing_reported(screen)


@pytest.mark.parametrize(("locale", "code"), BROWSER_LANGUAGES)
def test_the_language_of_the_browser_is_the_default(
    chromium: Browser, demo: Demo, locale: str, code: str
) -> None:
    """Without an address and without a stored choice, the browser says which language."""
    with open_in_language(chromium, demo, locale=locale) as screen:
        assert_language(screen.page, code)
        assert stored_language(screen.page) is None
        assert_nothing_reported(screen)


FONTS_OF = """() => {
  const family = (node) => getComputedStyle(node).fontFamily;
  const code = document.body.appendChild(document.createElement("code"));
  const found = {
    page: family(document.body),
    control: family(document.querySelector("#language-select")),
    code: family(code),
  };
  code.remove();
  return found;
}"""
"""The font lists that the styles give the page, a control and a piece of code."""


def test_the_japanese_page_alone_has_a_font_list_of_its_own(chromium: Browser, demo: Demo) -> None:
    """Japanese fonts come first on the Japanese page, and code keeps its fixed-pitch face."""
    with open_in_language(chromium, demo, query="?lang=ja") as screen:
        assert_language(screen.page, "ja")
        japanese = screen.page.evaluate(FONTS_OF)
        assert_nothing_reported(screen)
    with open_in_language(chromium, demo, query="?lang=zh-Hans") as screen:
        chinese = screen.page.evaluate(FONTS_OF)

    assert "Hiragino Sans" in japanese["page"], japanese
    assert "Hiragino Sans" not in chinese["page"], chinese
    for general in ("system-ui", "-apple-system"):
        assert general in chinese["page"], chinese
        assert general not in japanese["page"].split("Hiragino Sans")[0], japanese
    assert "PingFang SC" not in japanese["page"], japanese
    # A control takes the face of its page, and code does not.
    assert japanese["control"] == japanese["page"]
    assert chinese["control"] == chinese["page"]
    assert "monospace" in japanese["code"], japanese
    assert japanese["code"] == chinese["code"]


@pytest.mark.parametrize("width", [1280, 375])
def test_arabic_mirrors_the_page_without_a_sideways_scroll(
    chromium: Browser, demo: Demo, width: int
) -> None:
    """Right to left, on a desk and on a phone, no view is wider than its window."""
    viewport = {"width": width, "height": 900}
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(
        chromium, demo, token=engineer, query="?lang=ar", viewport=viewport
    ) as screen:
        page = screen.page
        assert_language(page, "ar")
        for view in VIEW_ROOTS:
            page.click(f"a[data-view='{view}']")
            wait_for_view(page, view)
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert overflow <= 0, f"{view} is {overflow}px wider than a window of {width}px"
        assert_nothing_reported(screen)


VALUES_AND_WHAT_FOLLOWS = """(root) => {
    const letter = /\\p{L}/u;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const found = [];
    for (let text = walker.nextNode(); text !== null; text = walker.nextNode()) {
        const data = text.data;
        const box = (start, end) => {
            const range = document.createRange();
            range.setStart(text, start);
            range.setEnd(text, end);
            const rect = range.getBoundingClientRect();
            return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
        };
        let from = data.indexOf("\\u2068");
        while (from !== -1) {
            const to = data.indexOf("\\u2069", from);
            if (to === -1) {
                break;
            }
            let next = to + 1;
            while (next < data.length && !letter.test(data[next])) {
                next += 1;
            }
            let last = next;
            while (last < data.length && letter.test(data[last])) {
                last += 1;
            }
            if (to > from + 1 && last > next) {
                found.push({
                    value: data.slice(from + 1, to),
                    after: data.slice(next, last),
                    valueBox: box(from + 1, to),
                    endBox: box(to - 1, to),
                    afterBox: box(next, next + 1),
                });
            }
            from = data.indexOf("\\u2068", to);
        }
    }
    return found;
}"""
"""Each value that a sentence holds apart, the word after it, and where they are drawn.

``valueBox`` is the whole value, ``endBox`` its last character and ``afterBox``
the first character of the word after it: a value of two words can break
over two lines, and its last character says on which line it ends.
"""


def test_arabic_draws_a_value_before_the_text_that_follows_it(
    chromium: Browser, demo: Demo
) -> None:
    """A count in Latin digits keeps its place in a sentence that runs from right to left.

    The value stands between U+2068 and U+2069, and the word after it is drawn
    to the left of the whole value on the line where the value ends, or below
    that line when the line breaks there.
    """
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(chromium, demo, token=engineer, query="?lang=ar") as screen:
        page = screen.page
        assert_language(page, "ar")
        measured = 0
        for view in VIEW_ROOTS:
            page.click(f"a[data-view='{view}']")
            wait_for_view(page, view)
            for found in page.locator("body").evaluate(VALUES_AND_WHAT_FOLLOWS):
                value, end, after = found["valueBox"], found["endBox"], found["afterBox"]
                if end["right"] - end["left"] <= 0 or after["right"] - after["left"] <= 0:
                    continue  # not on screen
                measured += 1
                where = f"{view}: {found['value']!r} then {found['after']!r}"
                if abs(after["top"] - end["top"]) >= 4:
                    assert after["top"] >= end["bottom"] - 4, where
                elif abs(value["top"] - end["top"]) < 4 and value["bottom"] - end["bottom"] < 4:
                    assert after["right"] <= value["left"] + 1, where
                else:
                    assert after["right"] <= end["right"] + 1, where
        assert measured > 0, "no sentence of the page held a value apart"
        assert_nothing_reported(screen)


@pytest.mark.parametrize("code", ["en", "ar"])
def test_a_column_heading_names_its_status_once_and_then_the_value_of_the_api(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """The heading of a board column ends with the value that the API uses, as code.

    A badge there would show the name of the status a second time in a
    translated page, so the heading holds no badge in any language.
    """
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(
        chromium, demo, view="board", token=engineer, query=f"?lang={code}"
    ) as screen:
        page = screen.page
        assert_language(page, code)
        heading = page.locator("#column-in_progress")
        heading.wait_for()
        value = heading.locator("code")
        assert value.text_content() == "in_progress"
        assert value.get_attribute("dir") == "ltr"
        assert heading.locator(".badge").count() == 0
        name = language_file(code)["board.column.in_progress"]
        assert (heading.text_content() or "").count(name) == 1
        assert_nothing_reported(screen)


# --------------------------------------------------------------------------
# Every box inside its parent
# --------------------------------------------------------------------------

WIDTHS = (320, 375, 768, 1024, 1280, 1920)
"""The widths of the window that the layout is measured at, in pixels."""

PERMIT_REQUIRED = "maintenance_order.permit_required"
"""A code of the API that is longer than a line of a narrow message."""

LONG_WORD = "abcdefghij" * 8
"""A word of 80 letters, longer than a line of a card."""

LONG_NAME = LONG_WORD[:64]
"""The same for a user name, a tag and a code of a location, which end at 64 characters."""

WHOLE_IDENTIFIER = 24
"""The most characters of an identifier that goes to the next line whole, as ``dom.js`` has it."""

LAYOUT_FAULTS = r"""(longestWhole) => {
  const HOLDERS = [
    ".board-root", ".column", ".card", ".message", ".tree-layout", ".asset-button",
    ".asset-detail", ".timeline", ".entry", "#main",
  ].join(", ");
  const BOXES = ".column, .card, .permit, .message, .asset-button, .asset-detail, .entry, pre";
  const faults = new Set();
  const name = (node) => `${node.tagName.toLowerCase()}.${node.className || node.id}`;
  const px = (number) => `${Math.round(number * 10) / 10}px`;

  // The page has no horizontal scroll.
  const { scrollWidth, clientWidth } = document.documentElement;
  if (scrollWidth > clientWidth) {
    faults.add(`the page scrolls sideways by ${px(scrollWidth - clientWidth)}`);
  }

  // Every element lies inside the box that holds it. What is in a <pre> scrolls there.
  for (const node of document.querySelectorAll("#main *")) {
    const holder = node.parentElement.closest(HOLDERS);
    if (node.getClientRects().length === 0 || node.parentElement.closest("pre") !== null) {
      continue;
    }
    const inner = node.getBoundingClientRect();
    const outer = holder.getBoundingClientRect();
    const sides = [outer.left - inner.left, inner.right - outer.right];
    if (node.matches(BOXES)) {
      sides.push(outer.top - inner.top, inner.bottom - outer.bottom);
    }
    if (Math.max(...sides) > 0.5) {
      faults.add(`${name(node)} leaves ${name(holder)} by ${px(Math.max(...sides))}`);
    }
  }

  // No column lies over another.
  const columns = [...document.querySelectorAll(".column")].map((node) => [
    node.getAttribute("aria-labelledby"),
    node.getBoundingClientRect(),
  ]);
  columns.forEach(([one, a], place) => {
    for (const [other, b] of columns.slice(place + 1)) {
      const across = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const down = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (across > 0.5 && down > 0.5) {
        faults.add(`${one} lies over ${other}`);
      }
    }
  });

  // The room that a box leaves for its lines.
  const room = (node) => {
    const style = getComputedStyle(node);
    const rect = node.getBoundingClientRect();
    const left = parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft);
    const right = parseFloat(style.borderRightWidth) + parseFloat(style.paddingRight);
    return { left: rect.left + left, right: rect.right - right };
  };
  // The block that lays out the lines of a text, and the texts in it.
  const blockOf = (node) => {
    let block = node;
    while (block.matches("bdi, span") && !block.matches(".badge")) {
      block = block.parentElement;
    }
    return block;
  };
  const textsOf = (node) => {
    const texts = [];
    const reader = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = reader.nextNode(); text !== null; text = reader.nextNode()) {
      texts.push(text);
    }
    return texts;
  };
  const widthOf = (rects) => rects.reduce((sum, rect) => sum + rect.width, 0);
  const LETTER = "\\p{Script=Latin}\\p{Script=Cyrillic}\\p{Script=Arabic}\\p{Script=Devanagari}";
  const WORD = new RegExp(`[${LETTER}\\p{M}\\p{N}_]+`, "gu");
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let text = walker.nextNode(); text !== null; text = walker.nextNode()) {
    const parent = text.parentElement;
    const range = document.createRange();
    range.selectNodeContents(text);
    if (range.getClientRects().length === 0 || parent.closest("pre, .visually-hidden") !== null) {
      continue;
    }

    // A text stays in the room of the box that holds it.
    const holder = parent.closest(HOLDERS);
    if (holder !== null) {
      const { left, right } = room(holder);
      for (const rect of range.getClientRects()) {
        if (left - rect.left > 1 || rect.right - right > 1) {
          const beyond = px(Math.max(left - rect.left, rect.right - right));
          faults.add(`the text "${text.data.slice(0, 40)}" leaves ${name(holder)} by ${beyond}`);
        }
      }
    }

    // A word breaks inside only when it is longer than a whole line. A short
    // value without a space, such as a user name, is one word with its hyphens.
    // A longer one may break after a hyphen, and each part of it is a word.
    // The code of a message has a test of its own.
    if (parent.closest(".message__code") !== null) {
      continue;
    }
    // What touches a value goes with it, so the line has to hold both.
    const line = room(blockOf(parent));
    const value = parent.closest(".identifier") ?? parent.closest("bdi");
    const whole =
      value !== null &&
      !/[ \n\t]/.test(value.textContent) &&
      (value.matches(".identifier") || value.textContent.length <= longestWhole);
    for (const word of whole ? [{ 0: text.data, index: 0 }] : text.data.matchAll(WORD)) {
      range.setStart(text, word.index);
      range.setEnd(text, word.index + word[0].length);
      const rects = [...range.getClientRects()];
      const lines = new Set(rects.map((rect) => Math.round(rect.top)));
      const width = whole
        ? textsOf(value).reduce((sum, part) => {
            range.selectNodeContents(part);
            return sum + widthOf([...range.getClientRects()]);
          }, 0)
        : widthOf(rects);
      if (lines.size > 1 && width < line.right - line.left - 1) {
        faults.add(`"${word[0]}" breaks inside, and a whole line holds it`);
      }
    }
  }

  // The punctuation that touches a value stays on its line: the bracket before
  // it, and the bracket, the comma or the stop after it, also with a no-break
  // space between them. Only a part of a value that is longer than a line
  // with its punctuation may lose it.
  for (const value of document.body.querySelectorAll("bdi")) {
    if (
      value.getClientRects().length === 0 ||
      value.closest("pre, .visually-hidden, .message__code") !== null
    ) {
      continue;
    }
    const block = blockOf(value);
    const letters = textsOf(block).flatMap((text) =>
      text.data.split("").map((letter, place) => ({ letter, text, place })),
    );
    const sentence = letters.map(({ letter }) => letter).join("");
    const start = letters.findIndex(({ text }) => value.contains(text));
    const end = start + value.textContent.length;
    const boxes = (from, to) =>
      letters.slice(from, to).map(({ text, place }) => {
        const range = document.createRange();
        range.setStart(text, place);
        range.setEnd(text, place + 1);
        return range.getBoundingClientRect();
      });
    const before = /[\p{Ps}\p{Pi}]+$/u.exec(sentence.slice(0, start))?.[0] ?? "";
    const after = /^[\u00a0\u202f]*[\p{Pe}\p{Pf}\p{Po}]+/u.exec(sentence.slice(end))?.[0] ?? "";
    const first = /^[^\s-]*-?/.exec(value.textContent)[0];
    const last = /[^\s-]*$/.exec(value.textContent)[0];
    const line = room(block);
    const height = parseFloat(getComputedStyle(block).lineHeight);
    for (const [mark, from, to] of [
      [before, start - before.length, start + first.length],
      [after, end - last.length, end + after.length],
    ]) {
      const rects = mark === "" ? [] : boxes(from, to);
      const middles = rects.map((rect) => (rect.top + rect.bottom) / 2);
      const apart = Math.max(...middles) - Math.min(...middles) > height / 2;
      if (apart && widthOf(rects) < line.right - line.left - 1) {
        faults.add(`"${mark}" stands on another line than "${value.textContent}"`);
      }
    }
  }
  return [...faults];
}"""
"""What is wrong with the layout of the view that is shown, as one sentence for each fault."""

CODE_LINES = """(node) => {
  const lines = [];
  let top = null;
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  for (let text = walker.nextNode(); text !== null; text = walker.nextNode()) {
    for (let place = 0; place < text.data.length; place += 1) {
      const range = document.createRange();
      range.setStart(text, place);
      range.setEnd(text, place + 1);
      const rect = range.getBoundingClientRect();
      if (top === null || Math.abs(rect.top - top) > 2) {
        lines.push("");
        top = rect.top;
      }
      lines[lines.length - 1] += text.data[place];
    }
  }
  const selection = window.getSelection();
  selection.selectAllChildren(node);
  const copied = selection.toString();
  selection.removeAllRanges();
  const room = node.getBoundingClientRect().width;
  node.style.width = "max-content";
  const needed = node.getBoundingClientRect().width;
  node.style.width = "";
  return { lines, copied, text: node.textContent, fits: needed <= room };
}"""
"""The lines of a code as they are drawn, what a copy of it gives, and whether it fits in one."""


OPEN_DETAILS = """() => {
  for (const node of document.querySelectorAll("details")) {
    node.open = true;
  }
}"""
"""Show what every entry of the timeline holds."""


def resize(page: Page, width: int) -> None:
    """Give the window this width, and wait until the page has it."""
    page.set_viewport_size({"width": width, "height": VIEWPORT["height"]})
    page.wait_for_function("(width) => window.innerWidth === width", arg=width)


def layout_faults(page: Page, shown: str) -> list[str]:
    """The faults of the layout at every width, each with its width and what is shown."""
    faults = []
    for width in WIDTHS:
        resize(page, width)
        found = page.evaluate(LAYOUT_FAULTS, WHOLE_IDENTIFIER)
        faults += [f"{shown}, {width} pixels wide: {fault}" for fault in found]
    return faults


def assert_no_faults(faults: list[str]) -> None:
    """Show the first faults as lines and not as a list."""
    assert faults == [], f"{len(faults)} faults of the layout\n" + "\n".join(faults[:60])


def assert_the_code_breaks_at_a_separator(code: Locator, text: str) -> bool:
    """A code is whole where it fits in its line, and else its lines end after a separator.

    Returns whether it fits.
    """
    drawn = code.evaluate(CODE_LINES)
    assert drawn["text"] == text
    assert drawn["copied"] == text
    assert "".join(drawn["lines"]) == text
    if drawn["fits"]:
        assert drawn["lines"] == [text]
    else:
        assert len(drawn["lines"]) > 1, drawn
        assert all(line.endswith((".", "_")) for line in drawn["lines"][:-1]), drawn
    return bool(drawn["fits"])


@pytest.mark.parametrize("code", LANGUAGES)
def test_no_box_leaves_its_parent_at_any_width(chromium: Browser, demo: Demo, code: str) -> None:
    """The three views, and a refusal in each, lie inside their boxes from 320 to 1920 pixels."""
    messages = language_file(code)
    refusal = answer(403, json.dumps({"status": 403, "error_code": PERMIT_REQUIRED}))
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        faults = layout_faults(page, "the board")
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.get_by_role("button", name=messages["action.order.start"], exact=True).click()
        card.locator(".message__code").wait_for()
        faults += layout_faults(page, "the board with a refusal")

        page.click("a[data-view='tree']")
        wait_for_view(page, "tree")
        page.locator("#tree-root .asset-button").first.click()
        faults += layout_faults(page, "the asset tree")

        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        page.evaluate(OPEN_DETAILS)
        faults += layout_faults(page, "the audit timeline")

        page.route("**/api/v1/assets*", refusal)
        page.click("a[data-view='tree']")
        page.locator("#tree-root .message__code").wait_for()
        faults += layout_faults(page, "the refused asset tree")

        page.route("**/api/v1/audit-entries*", refusal)
        page.click("a[data-view='audit']")
        page.locator("#audit-root .message__code").wait_for()
        faults += layout_faults(page, "the refused audit timeline")

        assert_no_faults(faults)
        assert screen.uncaught == [], screen.uncaught
        assert page.evaluate("() => window.policyViolations") == []


@pytest.mark.parametrize("code", ["en", "ar"])
def test_a_code_under_a_refusal_breaks_only_where_it_does_not_fit(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """The code stands whole in a wide card and in two lines in a narrow one, and copies whole."""
    messages = language_file(code)
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.get_by_role("button", name=messages["action.order.start"], exact=True).click()
        shown = card.locator(".message__code")
        shown.wait_for()
        fits = {}
        for width in WIDTHS:
            resize(page, width)
            fits[width] = assert_the_code_breaks_at_a_separator(shown, PERMIT_REQUIRED)
        assert not fits[1280], "the code fits in a card of 1280 pixels: this test measures nothing"
        assert fits[1920], "the code fits in no card: this test measures half of it"


def enter_long_words(demo: Demo, name: str = LONG_NAME, word: str = LONG_WORD) -> Demo:
    """Enter one long word wherever the API takes a text, as a user with a long name.

    Two orders hold it. One is done, with a closed permit and the notes of both.
    The other is scheduled and has no permit, so its start is refused. ``name`` is
    the user name, the tag and the code of the location, and ``word`` the other texts.
    """
    with api(demo, SEED_ADMIN) as admin:
        account = {"username": name, "display_name": word, "role": "engineer"}
        user = admin.post("/users", json=account).raise_for_status().json()["id"]
        token = admin.post(f"/users/{user}/tokens", json={"label": "demo"}).raise_for_status()
    named = replace(demo, tokens=demo.tokens | {name: token.json()["token"]})

    with api(named, name) as engineer, api(named, SEED_REVIEWER) as reviewer:

        def enter(client: httpx.Client, path: str, **body: str) -> str:
            return str(client.post(path, json=body).raise_for_status().json()["id"])

        site = enter(engineer, "/locations", kind="site", code=name, name=word)
        asset = enter(
            engineer,
            "/assets",
            tag=name,
            name=word,
            asset_type=word,
            criticality="critical",
            location_id=site,
        )
        orders = [
            enter(
                engineer,
                "/maintenance-orders",
                order_type="preventive",
                asset_id=asset,
                title=word,
                description=word,
                due_date="2027-01-31",
            )
            for _ in range(2)
        ]
        for order in orders:
            enter(engineer, f"/maintenance-orders/{order}/schedule")
        permit = enter(engineer, "/work-permits", order_id=orders[0], scope=word)
        enter(reviewer, f"/work-permits/{permit}/issue")
        enter(engineer, f"/maintenance-orders/{orders[0]}/start")
        enter(engineer, f"/work-permits/{permit}/close", completion_note=word)
        enter(engineer, f"/maintenance-orders/{orders[0]}/complete", completion_notes=word)
    return named


@pytest.mark.parametrize("code", ["en", "ar"])
def test_a_long_word_breaks_inside_its_box(chromium: Browser, demo: Demo, code: str) -> None:
    """A word of 80 letters in every text of an order, a permit, an asset and a user."""
    messages = language_file(code)
    demo = enter_long_words(demo)
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[LONG_NAME], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        done = column(page, "done").locator("article.card", has_text=LONG_WORD)
        assert (done.text_content() or "").count(LONG_WORD) == 6
        faults = layout_faults(page, "the board")
        card = column(page, "scheduled").locator("article.card", has_text=LONG_WORD)
        card.get_by_role("button", name=messages["action.order.start"], exact=True).click()
        card.locator("form").wait_for()
        faults += layout_faults(page, "the board with a refusal and a form")

        page.click("a[data-view='tree']")
        wait_for_view(page, "tree")
        page.locator("#tree-root .asset-button", has_text=LONG_WORD).click()
        faults += layout_faults(page, "the asset tree")

        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        page.evaluate(OPEN_DETAILS)
        faults += layout_faults(page, "the audit timeline")

        assert_no_faults(faults)
        assert screen.uncaught == [], screen.uncaught


def test_a_long_code_in_a_badge_breaks_inside_its_card(chromium: Browser, demo: Demo) -> None:
    """A type of order that the page has no name for is shown as it came, in a badge."""
    order_type = LONG_WORD[:60]

    def with_a_long_type(route: Route) -> None:
        body = route.fetch().json()
        body["items"][0]["order_type"] = order_type
        route.fulfill(json=body)

    with open_in_language(
        chromium,
        demo,
        view="board",
        token=demo.tokens[SEED_ENGINEER],
        answers={"**/api/v1/maintenance-orders*": with_a_long_type},
    ) as screen:
        page = screen.page
        badge = page.locator("article.card .badge", has_text=order_type)
        assert badge.count() == 1
        assert_no_faults(layout_faults(page, "the board"))
        assert_nothing_reported(screen)


def test_a_long_name_in_a_badge_stays_inside_the_details_of_an_asset(
    chromium: Browser, demo: Demo
) -> None:
    """One word, or several, longer than the column of the values in a narrow window."""
    status = LONG_WORD[:60]
    criticality = "waiting for a part that the supplier has on order"

    def with_long_names(route: Route) -> None:
        body = route.fetch().json()
        body["items"][0] |= {"status": status, "criticality": criticality}
        route.fulfill(json=body)

    with open_in_language(
        chromium,
        demo,
        token=demo.tokens[SEED_ENGINEER],
        answers={"**/api/v1/assets*": with_long_names},
    ) as screen:
        page = screen.page
        page.locator("#tree-root .asset-button", has_text=status).click()
        for name in (status, criticality):
            assert page.locator("#asset-detail .badge", has_text=name).count() == 1
        assert_no_faults(layout_faults(page, "the asset tree"))
        assert_nothing_reported(screen)


PLACES = """(selector) => [...document.querySelectorAll(selector)]
  .filter((node) => node.getClientRects().length > 0)
  .map((node) => node.getBoundingClientRect())
  .map((box) => [box.x, box.y, box.width, box.height].map((side) => Math.round(side * 10) / 10))"""
"""The place and the size of each box that is shown, to a tenth of a pixel."""

LONG_WORD_RULES_TAKEN_BACK = """
  body { overflow-wrap: normal !important; }
  .message__detail, .field-list dd, .entry__headline { overflow-wrap: anywhere !important; }
  .column ul, .timeline { grid-template-columns: none !important; }
  .identifier { display: inline !important; }
  .badge {
    white-space: nowrap !important;
    max-width: none !important;
    overflow-wrap: inherit !important;
    border-radius: 999px !important;
  }
"""
"""The styles that take back the rules for a word longer than its line.

The page is then laid out as before those rules, when only a detail, a field and
the headline of an entry broke such a word.
"""

ADD_STYLES = """(css) => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(css);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
}"""
"""Lay the page out with these styles after its own."""

DROP_ADDED_STYLES = "() => { document.adoptedStyleSheets = []; }"
"""Lay the page out with its own styles alone."""

COLUMN_PLACES = [(16, 300), (332, 300), (648, 300), (964, 300), (16, 300)]
"""The left side and the width of each column in a window of 1280 pixels.

They follow from the styles and not from the fonts of the machine.
"""

CARD_INSET = 10.6
"""From the side of a column to its cards: a border and the padding."""


@pytest.mark.parametrize("code", LANGUAGES)
def test_the_rules_for_a_long_word_move_nothing_that_fits(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """With the demo data and no refusal, every box at 1280 pixels is where it was without them."""
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        expected = [
            (1280 - left - width if code == "ar" else left, width) for left, width in COLUMN_PLACES
        ]
        assert [(x, width) for x, _, width, _ in page.evaluate(PLACES, ".column")] == expected
        for place, (left, width) in enumerate(expected):
            inner = (round(left + CARD_INSET, 1), round(width - 2 * CARD_INSET, 1))
            cards = page.evaluate(PLACES, f".column:nth-child({place + 1}) .card")
            assert cards != []
            assert all((x, size) == inner for x, _, size, _ in cards), (inner, cards)

        boxes = {
            "board": ".column, .card, .permit",
            "tree": "#tree-root li, #asset-detail, #asset-detail dd",
            "audit": ".entry",
        }
        with_rules = {}
        for view, selector in boxes.items():
            page.click(f"a[data-view='{view}']")
            wait_for_view(page, view)
            if view == "tree":
                page.locator("#tree-root .asset-button").first.click()
            with_rules[view] = page.evaluate(PLACES, selector)
            assert with_rules[view] != []
            page.evaluate(ADD_STYLES, LONG_WORD_RULES_TAKEN_BACK)
            assert page.evaluate(PLACES, selector) == with_rules[view], view
            page.evaluate(DROP_ADDED_STYLES)
        assert_nothing_reported(screen)


NARROW_WIDTHS = (320, 375, 768)
"""The widths at which the page is compared with itself without the rules for a long word."""

GOT_WORSE = r"""({ takenBack, longestWhole }) => {
  const textsOf = (node) => {
    const texts = [];
    const reader = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = reader.nextNode(); text !== null; text = reader.nextNode()) {
      texts.push(text);
    }
    return texts;
  };
  const rangeOf = (text, start, end) => {
    const range = document.createRange();
    range.setStart(text, start);
    range.setEnd(text, end);
    return range;
  };
  const isShown = (node) =>
    node.getClientRects().length > 0 && node.closest("pre, .visually-hidden") === null;

  // The words. A short value without a space is one word with its hyphens, and
  // each part of a longer one between two hyphens is a word. Thai sets
  // no space between words, so a dictionary finds them. Chinese and Japanese
  // may break after any letter and have no word to keep.
  const LETTER =
    "\\p{Script=Latin}\\p{Script=Cyrillic}\\p{Script=Arabic}\\p{Script=Devanagari}\\p{Script=Thai}";
  const WORD = new RegExp(`[${LETTER}\\p{M}\\p{N}_]+`, "gu");
  const thai = new Intl.Segmenter("th", { granularity: "word" });
  const words = [];
  for (const text of textsOf(document.body)) {
    const parent = text.parentElement;
    if (!isShown(parent) || text.data.trim() === "") {
      continue;
    }
    const value = parent.closest(".identifier") ?? parent.closest("bdi");
    const whole =
      value !== null &&
      !/[ \n\t]/.test(value.textContent) &&
      (value.matches(".identifier") || value.textContent.length <= longestWhole);
    for (const run of whole ? [{ 0: text.data, index: 0 }] : text.data.matchAll(WORD)) {
      const parts = /\p{Script=Thai}/u.test(run[0])
        ? [...thai.segment(run[0])]
        : [{ segment: run[0], index: 0 }];
      for (const { segment, index } of parts) {
        const start = run.index + index;
        const range = rangeOf(text, start, start + segment.length);
        words.push({ parent, word: segment, text: text.data, ranges: [range] });
      }
    }
  }

  // The names: what a person reads at a glance or presses. One that holds a
  // short identifier is left out here, and compared as a line of the page.
  const NAMES = ".badge, button, .tabs a, label, h1, h2, h3, summary, dt, dd";
  const names = [...document.querySelectorAll(NAMES)]
    .filter((node) => isShown(node) && node.querySelector(".identifier") === null)
    .map((node) => ({
      node,
      ranges: textsOf(node).map((text) => rangeOf(text, 0, text.data.length)),
    }));

  // The sentences and the lines: each block, with the texts that it lays out
  // and the identifiers in them.
  const blocks = new Map();
  for (const text of textsOf(document.body)) {
    if (!isShown(text.parentElement) || text.data.trim() === "") {
      continue;
    }
    let node = text.parentElement;
    while (getComputedStyle(node).display.startsWith("inline")) {
      node = node.parentElement;
    }
    const block = blocks.get(node) ?? { node, ranges: [], short: new Set(), long: false };
    blocks.set(node, block);
    block.ranges.push(rangeOf(text, 0, text.data.length));
    const short = text.parentElement.closest(".identifier");
    const value = text.parentElement.closest("bdi");
    if (short !== null) {
      block.short.add(short);
    } else if (value !== null && !/\s/.test(value.textContent)) {
      block.long ||= value.textContent.length > longestWhole;
    }
  }
  const sentences = [...blocks.values()];
  const entries = [...document.querySelectorAll(".entry")];

  const rectsOf = (ranges) =>
    ranges.flatMap((range) => [...range.getClientRects()]).filter((rect) => rect.width > 0);
  const linesOf = (node, ranges) => {
    const apart = parseFloat(getComputedStyle(node).lineHeight) / 2;
    const lines = [];
    for (const { top, bottom } of rectsOf(ranges)) {
      const middle = (top + bottom) / 2;
      if (!lines.some((line) => Math.abs(line - middle) < apart)) {
        lines.push(middle);
      }
    }
    return lines.length;
  };
  // Whether it goes beyond the room for the lines of a box that holds it.
  const leaves = (node, rects) => {
    for (let box = node; box !== document.documentElement; box = box.parentElement) {
      const style = getComputedStyle(box);
      if (style.display === "inline") {
        continue;
      }
      const side = (name) =>
        parseFloat(style[`border${name}Width`]) + parseFloat(style[`padding${name}`]);
      const { left, right } = box.getBoundingClientRect();
      const [from, to] = [left + side("Left"), right - side("Right")];
      if (rects.some((rect) => from - rect.left > 1 || rect.right - to > 1)) {
        return true;
      }
    }
    return false;
  };

  const linesNow = {
    words: words.map(({ parent, ranges }) => linesOf(parent, ranges)),
    names: names.map(({ node, ranges }) => linesOf(node, ranges)),
    sentences: sentences.map(({ node, ranges }) => linesOf(node, ranges)),
  };
  const sizeOf = (node) => node.getBoundingClientRect();
  const widthsNow = sentences.map(({ node }) => sizeOf(node).width);
  const heightsNow = entries.map((entry) => sizeOf(entry).height);
  // A copy: the list of the document changes with the page.
  const own = [...document.adoptedStyleSheets];
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(takenBack);
  document.adoptedStyleSheets = [...own, sheet];

  const faults = [];
  const compared = { words: 0, names: 0, sentences: 0, long: 0, entries: 0 };
  words.forEach(({ parent, word, text, ranges }, place) => {
    if (linesOf(parent, ranges) !== 1 || leaves(parent, rectsOf(ranges))) {
      return;
    }
    compared.words += 1;
    if (linesNow.words[place] > 1) {
      faults.push(`"${word}" breaks inside in "${text.slice(0, 60)}", and stood whole before`);
    }
  });
  const { scrollWidth, clientWidth } = document.documentElement;
  names.forEach(({ node, ranges }, place) => {
    if (
      scrollWidth > clientWidth ||
      leaves(node.parentElement, [...node.getClientRects()]) ||
      leaves(node, rectsOf(ranges))
    ) {
      return;
    }
    compared.names += 1;
    const before = linesOf(node, ranges);
    const now = linesNow.names[place];
    if (now > before) {
      const name = `${node.tagName.toLowerCase()} "${node.textContent.slice(0, 60)}"`;
      faults.push(`${name} has ${now} lines, and had ${before} before`);
    }
  });
  const broke = (short) =>
    linesOf(short, textsOf(short).map((text) => rangeOf(text, 0, text.data.length))) > 1;
  sentences.forEach(({ node, ranges, short, long }, place) => {
    const onlyLong = long && short.size === 0;
    if (
      Math.abs(sizeOf(node).width - widthsNow[place]) > 0.1 ||
      [...short].some(broke) ||
      (!onlyLong && leaves(node, rectsOf(ranges)))
    ) {
      return;
    }
    compared.sentences += 1;
    compared.long += onlyLong ? 1 : 0;
    const before = linesOf(node, ranges);
    const now = linesNow.sentences[place];
    if (now !== before) {
      const text = node.textContent.slice(0, 60);
      faults.push(`the sentence "${text}" has ${now} lines, and had ${before} before`);
    }
  });
  entries.forEach((entry, place) => {
    const parts = [...entry.querySelectorAll("*")].filter(isShown);
    if (
      [...entry.querySelectorAll(".identifier")].some(broke) ||
      leaves(entry, parts.flatMap((part) => [...part.getClientRects()]))
    ) {
      return;
    }
    compared.entries += 1;
    const before = sizeOf(entry).height;
    const now = heightsNow[place];
    if (now > before + 0.5) {
      const text = entry.textContent.slice(0, 60);
      faults.push(`the entry "${text}" is ${now} pixels high, and was ${before} before`);
    }
  });
  document.adoptedStyleSheets = own;
  return { faults, ...compared };
}"""
"""What these styles, which take rules back, show to be worse with the rules.

Before is the page with the rules taken back. Four things are worse:

- A word that stood whole before, and inside every box that holds it, breaks
  inside now.
- A badge, a button, a tab, a label, a heading, or a name or a value in a list of
  fields has more lines now. It counts only where it was inside every box that
  holds it and the page did not scroll sideways, and where it holds no short
  identifier.
- A sentence, or another block with a text of its own, has another number of lines.
- An entry of the audit timeline is taller.

Three kinds of sentence are left out, because the rules are there to change them:

- One whose box had another width before. A text that could not break made it
  wider, and the other boxes beside it too.
- One with an identifier of at most 24 characters that broke inside before. It
  goes to the next line whole now.
- One that went beyond a box before, such as a long badge. It has more lines now.
  A sentence whose identifiers are all longer than 24 characters is compared also
  then.

An entry is left out for the second and the third reason.
"""

KEEP_THE_TIMELINE_IN_THE_PAGE = """
  .timeline { grid-template-columns: minmax(0, 1fr) !important; }
"""
"""Leave the timeline as wide as the page when the rules are taken back.

Else one long badge makes every entry wider, and then no entry can be compared.
"""


def got_worse(
    page: Page,
    shown: str,
    taken_back: str = LONG_WORD_RULES_TAKEN_BACK,
    at_every_width: tuple[str, ...] = ("words", "sentences"),
) -> list[str]:
    """What got worse at each narrow width, each with its width and what is shown.

    ``at_every_width`` names what has to be compared at each of them, so that
    this does not measure nothing.
    """
    faults = []
    names = 0
    for width in NARROW_WIDTHS:
        resize(page, width)
        found = page.evaluate(
            GOT_WORSE, {"takenBack": taken_back, "longestWhole": WHOLE_IDENTIFIER}
        )
        for kind in at_every_width:
            assert found[kind] > 0, f"{shown}, {width} pixels wide: {kind}: none was compared"
        names += found["names"]
        faults += [f"{shown}, {width} pixels wide: {fault}" for fault in found["faults"]]
    assert names > 0, f"{shown}: no badge, button, label or heading was compared"
    return faults


def timeline_got_worse(page: Page, shown: str) -> list[str]:
    """The same for the audit timeline, and again with every entry as wide as it is now."""
    return got_worse(page, shown) + got_worse(
        page,
        f"{shown} as wide as the page",
        LONG_WORD_RULES_TAKEN_BACK + KEEP_THE_TIMELINE_IN_THE_PAGE,
        ("words", "sentences", "long", "entries"),
    )


@pytest.mark.parametrize("code", LANGUAGES)
def test_the_rules_for_a_long_word_make_nothing_worse_in_a_narrow_window(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """With the demo data and no refusal, nothing breaks, wraps or grows that did not before.

    The rules let a box be narrower than its longest word. A word that breaks
    for that reason fills the lines of its box, so only the page without the
    rules shows that the box had room for it. A sentence with a long identifier,
    such as the id of a site, has the lines that it had. ``GOT_WORSE`` says what
    is left out.
    """
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        assert_language(page, code)
        faults = got_worse(page, f"{code}, the board")

        page.click("a[data-view='tree']")
        wait_for_view(page, "tree")
        assets = page.locator("#tree-root .asset-button")
        assert assets.count() == demo.counts["assets"]
        for asset in assets.all():
            asset.click()
            tag = asset.locator(".node-name").text_content()
            assert tag in (page.locator("#asset-detail").text_content() or "")
            faults += got_worse(page, f"{code}, the asset tree with {tag}")

        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        faults += timeline_got_worse(page, f"{code}, the audit timeline")

        assert faults == [], f"{len(faults)} things got worse\n" + "\n".join(faults[:60])
        assert_nothing_reported(screen)


def test_the_comparison_sees_a_word_that_breaks_and_a_badge_that_wraps(
    chromium: Browser, demo: Demo
) -> None:
    """Two rules that do harm are reported, and the page without them is the one before."""
    harm = """
      .card__actions button { width: 3.5rem; overflow-wrap: anywhere; }
      .badge { width: min-content; white-space: normal; }
    """
    taken_back = """
      .card__actions button { width: auto !important; }
      .badge { width: auto !important; white-space: nowrap !important; }
    """
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[SEED_ENGINEER], query="?lang=de"
    ) as screen:
        page = screen.page
        page.evaluate(ADD_STYLES, harm)
        faults = got_worse(page, "the board", taken_back)
        for width in NARROW_WIDTHS:
            shown = f"the board, {width} pixels wide: "
            word = '"Einplanen" breaks inside in "Einplanen", and stood whole before'
            assert shown + word in faults, faults
            badge = 'span "in Arbeit" has 2 lines, and had 1 before'
            assert shown + badge in faults, faults
        page.evaluate(DROP_ADDED_STYLES)
        assert got_worse(page, "the board", taken_back) == []


LONG_IDENTIFIERS_WHOLE = ".entry .raw, .entry .muted bdi { display: inline-block; }"
"""A rule that does harm: an id longer than a line starts on a line of its own."""


def test_the_comparison_sees_a_sentence_and_an_entry_that_grow(
    chromium: Browser, demo: Demo
) -> None:
    """A long id that does not wrap with its sentence is reported at 320 and 375 pixels."""
    taken_back = ".entry .raw, .entry .muted bdi { display: inline !important; }"
    with open_in_language(
        chromium, demo, view="audit", token=demo.tokens[SEED_ENGINEER], query="?lang=en"
    ) as screen:
        page = screen.page
        page.evaluate(ADD_STYLES, LONG_IDENTIFIERS_WHOLE)
        faults = got_worse(page, "the timeline", taken_back)
        for width in (320, 375):
            shown = f"the timeline, {width} pixels wide: "
            for grown in ('the sentence "Concerns site:', 'the entry "'):
                assert any(fault.startswith(shown + grown) for fault in faults), (grown, faults[:9])
        page.evaluate(DROP_ADDED_STYLES)
        assert got_worse(page, "the timeline", taken_back) == []


LONGEST_WHOLE_NAME = "night-shift-north-crew-a"
"""A user name, a tag and a code of 24 characters. One more makes a name that wraps."""

LINES_OF = """([selector, value]) => {
  const lines = [];
  for (const node of document.querySelectorAll(selector)) {
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = walker.nextNode(); text !== null; text = walker.nextNode()) {
      const start = text.data.indexOf(value);
      if (start >= 0 && text.parentElement.closest("pre") === null) {
        const range = document.createRange();
        range.setStart(text, start);
        range.setEnd(text, start + value.length);
        lines.push(new Set([...range.getClientRects()].map((rect) => rect.top)).size);
      }
    }
  }
  return lines;
}"""
"""The number of lines of a value, for each place in these elements that shows it."""


@pytest.mark.parametrize("code", ["en", "ar"])
def test_a_name_of_24_characters_stands_on_one_line_in_a_narrow_window(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """At 320 pixels a line of a card and of an entry holds the longest name that stays whole."""
    name = LONGEST_WHOLE_NAME
    assert len(name) == WHOLE_IDENTIFIER
    demo = enter_long_words(demo, name, "Inspection")
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[name], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        resize(page, 320)
        # The asset of two orders and who requested the permit of one.
        assert page.evaluate(LINES_OF, [".card", name]) == [1, 1, 1]
        faults = page.evaluate(LAYOUT_FAULTS, WHOLE_IDENTIFIER)

        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        entries = page.evaluate(LINES_OF, [".entry", name])
        assert entries != []
        assert set(entries) == {1}
        page.evaluate(OPEN_DETAILS)
        faults += page.evaluate(LAYOUT_FAULTS, WHOLE_IDENTIFIER)
        assert_no_faults(faults)
        assert_nothing_reported(screen)


@pytest.mark.parametrize("code", ["en", "ar"])
def test_a_name_of_25_characters_wraps_as_without_the_rules(
    chromium: Browser, demo: Demo, code: str
) -> None:
    """As a user name, a tag and a code, it leaves every sentence of the three views as it was."""
    name = LONGEST_WHOLE_NAME + "b"
    assert len(name) == WHOLE_IDENTIFIER + 1
    demo = enter_long_words(demo, name, "Inspection")
    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[name], query=f"?lang={code}"
    ) as screen:
        page = screen.page
        assert len(page.evaluate(LINES_OF, [".card", name])) == 3
        faults = got_worse(page, "the board")
        page.click("a[data-view='tree']")
        wait_for_view(page, "tree")
        page.locator("#tree-root .asset-button", has_text=name).click()
        faults += got_worse(page, "the asset tree", at_every_width=("words", "sentences", "long"))
        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        faults += timeline_got_worse(page, "the audit timeline")
        assert_no_faults(faults)
        assert_nothing_reported(screen)


ID_LINES = """() => [...document.querySelectorAll(".entry__headline .raw")].map((node) => {
  const range = document.createRange();
  range.selectNodeContents(node);
  const { right } = node.closest(".entry__headline").getBoundingClientRect();
  const lines = new Map([...range.getClientRects()].map((rect) => [rect.top, right - rect.right]));
  return [...lines.values()];
})"""
"""For each line of the id of each entry, how far it ends from the right side of the headline."""


def test_an_id_of_two_lines_keeps_to_the_side_of_an_arabic_page(
    chromium: Browser, demo: Demo
) -> None:
    """Each line of an id after its first one ends at the right, where the lines around it start.

    The first may stand after other words on its line.
    """
    with open_in_language(
        chromium, demo, view="audit", token=demo.tokens[SEED_ENGINEER], query="?lang=ar"
    ) as screen:
        page = screen.page
        resize(page, 320)
        drawn = page.evaluate(ID_LINES)
        assert drawn != []
        for lines in drawn:
            assert len(lines) > 1, "the id fits in a line: this test measures nothing"
            assert all(abs(away) < 1 for away in lines[1:]), lines

        # An id that starts on a line of its own has its lines at the left.
        page.evaluate(ADD_STYLES, LONG_IDENTIFIERS_WHOLE)
        assert all(lines[-1] > 1 for lines in page.evaluate(ID_LINES))
        page.evaluate(DROP_ADDED_STYLES)
        assert_nothing_reported(screen)


SCREENSHOT_DIR = os.environ.get("CFM_SCREENSHOT_DIR")
"""Where the pictures of the page go. CI keeps them as an artifact of the run."""


@pytest.mark.parametrize("code", LANGUAGES)
def test_each_language_is_photographed_for_a_reader_to_look_at(
    chromium: Browser, demo: Demo, tmp_path: Path, code: str
) -> None:
    """A picture of every view in every language, the whole page, 1280 pixels wide.

    No test can say whether a page reads well, so a person looks at these.
    """
    folder = Path(SCREENSHOT_DIR) if SCREENSHOT_DIR else tmp_path / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(chromium, demo, token=engineer, query=f"?lang={code}") as screen:
        page = screen.page
        assert_language(page, code)
        for view in VIEW_ROOTS:
            page.click(f"a[data-view='{view}']")
            wait_for_view(page, view)
            picture = folder / f"{code}-{view}.png"
            page.screenshot(path=str(picture), full_page=True)
            assert picture.stat().st_size > 0, picture.name
        assert_nothing_reported(screen)


PAIRS_DIR = os.environ.get("CFM_PAIRS_DIR")
"""Where the pairs of narrow pictures go. CI keeps them as an artifact of their own."""

IN_THE_FLOW = ".asset-detail { position: static !important; }"
"""Keep the details of an asset in their place in a picture of the whole page.

They follow the window as it scrolls, and a picture of the whole page may miss them.
"""


@pytest.mark.parametrize("code", ["en", "de", "ru", "pl", "fr", "ar"])
def test_the_narrow_page_is_photographed_with_and_without_the_rules_for_a_long_word(
    chromium: Browser, demo: Demo, tmp_path: Path, code: str
) -> None:
    """Every view at 320 and 375 pixels, the whole page, in pairs whose names sort together.

    The first of a pair is the page with the rules taken back. A person compares the two.
    """
    folder = Path(PAIRS_DIR) if PAIRS_DIR else tmp_path / "pairs"
    folder.mkdir(parents=True, exist_ok=True)
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(chromium, demo, token=engineer, query=f"?lang={code}") as screen:
        page = screen.page
        assert_language(page, code)
        for view in VIEW_ROOTS:
            page.click(f"a[data-view='{view}']")
            wait_for_view(page, view)
            if view == "tree":
                page.locator("#tree-root .asset-button").first.click()
            page.mouse.move(0, 0)
            for width in (320, 375):
                resize(page, width)
                pair = folder / f"{view}-{width}-{code}"
                page.evaluate(ADD_STYLES, LONG_WORD_RULES_TAKEN_BACK + IN_THE_FLOW)
                page.screenshot(path=f"{pair}-1-rules-taken-back.png", full_page=True)
                page.evaluate(DROP_ADDED_STYLES)
                page.evaluate(ADD_STYLES, IN_THE_FLOW)
                page.screenshot(path=f"{pair}-2-rules-in-use.png", full_page=True)
                page.evaluate(DROP_ADDED_STYLES)
        assert_nothing_reported(screen)


@pytest.mark.parametrize("code", LANGUAGES)
def test_each_language_says_that_a_card_is_out_of_date_and_then_reads_it(
    chromium: Browser, demo: Demo, tmp_path: Path, code: str
) -> None:
    """A refusal, the notice under it and the advice after the next read, with their pictures.

    The card is narrow, and the sentences of some languages are long.
    """
    folder = Path(SCREENSHOT_DIR) if SCREENSHOT_DIR else tmp_path / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    engineer = demo.tokens[SEED_ENGINEER]
    with open_in_language(
        chromium, demo, view="board", token=engineer, query=f"?lang={code}"
    ) as screen:
        page = screen.page
        page.route(PERMIT_READS, refuse)
        messages = language_file(code)
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        card.get_by_role("button", name=messages["action.order.start"], exact=True).click()
        notice = card.locator(".message.level-warning")
        notice.wait_for()
        assert messages["board.out_of_date"] in notice.inner_text()
        assert english_left(page, code) == []
        card.screenshot(path=str(folder / f"{code}-card-out-of-date.png"))

        page.unroute(PERMIT_READS)
        with api(demo, SEED_REVIEWER) as client:
            client.post(
                f"/work-permits/{permit_id(client, SCHEDULED_ORDER)}/issue"
            ).raise_for_status()
        card.get_by_role("button", name=messages["board.read_again"], exact=True).click()
        notice.wait_for(state="detached")
        assert messages["board.permit.issued"] in card.locator(".message").inner_text()
        assert english_left(page, code) == []
        card.screenshot(path=str(folder / f"{code}-card-permit-issued.png"))
        assert card.evaluate("(node) => node.scrollWidth <= node.clientWidth"), "a text is cut off"
        assert screen.uncaught == [], screen.uncaught
        assert page.evaluate("() => window.policyViolations") == []


def test_every_text_of_the_page_comes_from_the_language_file(chromium: Browser, demo: Demo) -> None:
    """The page is given a pseudo language, and nothing on it may be left outside.

    The request for the language file is answered with the English sentences,
    each one between two marks. Every word that the page then shows is inside
    the marks or is data: a title, a name, a scope, an identifier, a number or
    a sentence of the server, each in an element that says so. A sentence that
    the markup or a script still held as a literal has no marks and fails here.
    """
    opened, closed = MARKS
    english = language_file("en")
    pseudo = {key: f"{opened}{sentence}{closed}" for key, sentence in english.items()}
    answers = {"**/ui/locales/en.json": pseudo}

    def unmarked(page: Page) -> list[str]:
        return list(page.evaluate(UNMARKED, list(MARKS)))

    with open_in_language(
        chromium, demo, token=demo.tokens[SEED_ENGINEER], answers=answers
    ) as screen:
        page = screen.page
        # The title is the name that the server gives the installation.
        named = httpx.get(f"{demo.base_url}/ui/config.json").json()["app_name"]
        assert page.title() == named
        assert opened in page.locator("a[data-view='tree']").inner_text()
        page.locator("#tree-root .asset-button").first.click()
        page.locator("#asset-detail dl").wait_for()
        assert unmarked(page) == []

        page.click("a[data-view='board']")
        wait_for_view(page, "board")
        card = page.locator("article.card", has_text=SCHEDULED_ORDER)
        request = pseudo["action.permit.request"]
        card.get_by_role("button", name=request, exact=True).click()
        card.locator("form").wait_for()
        assert unmarked(page) == []
        # The API refuses this start, so the card shows a refusal with its code.
        card.get_by_role("button", name=pseudo["action.order.start"], exact=True).click()
        card.locator(".message.level-error").wait_for()
        assert "maintenance_order.permit_required" in card.inner_text()
        assert unmarked(page) == []
        # The read that follows the next refusal fails, and the card says so.
        page.route(PERMIT_READS, refuse)
        card.get_by_role("button", name=pseudo["action.order.start"], exact=True).click()
        card.locator(".message.level-warning").wait_for()
        assert unmarked(page) == []
        page.unroute(PERMIT_READS)

        page.click("a[data-view='audit']")
        wait_for_view(page, "audit")
        assert page.locator(VIEW_LANDMARKS["audit"]).count() > 0
        assert unmarked(page) == []
        assert screen.uncaught == [], screen.uncaught
        assert page.evaluate("() => window.policyViolations") == []

    with open_in_language(
        chromium, demo, view="board", token=demo.tokens[SEED_VIEWER], answers=answers
    ) as screen:
        assert screen.page.locator("#board-root article.card").count() > 0
        assert unmarked(screen.page) == []
        assert_nothing_reported(screen)

    with open_in_language(chromium, demo, answers=answers) as screen:
        page = screen.page
        assert unmarked(page) == []
        page.fill("#token-input", "not-a-real-token")
        page.click("#token-form button[type='submit']")
        page.locator("#banner").wait_for(state="visible")
        assert "auth.invalid_token" in page.locator("#banner").inner_text()
        assert unmarked(page) == []
        assert screen.uncaught == [], screen.uncaught
        # The form was sent and a script took it: `form-action 'none'` has nothing to report.
        assert page.evaluate("() => window.policyViolations") == []
