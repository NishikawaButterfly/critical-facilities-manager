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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from cfm.config import Settings
from cfm.demo import SEED_ENGINEER, SEED_REVIEWER, SEED_VIEWER, seed_demo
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
