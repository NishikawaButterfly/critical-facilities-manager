"""The bundled web frontend: how it is served, and what it assumes of the API.

The frontend has no test runner of its own -- it is plain ES modules with no
build step -- so the checks that keep it honest live here, in the suite that
already runs everywhere. They fall into three groups: the files reach the
browser correctly labelled, the page's assumptions about the API are pinned to
the API's own definitions, and the shipped JavaScript stays inside the rules it
claims to follow.
"""

from __future__ import annotations

import json
import mimetypes
import shutil
import subprocess
import tomllib
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cfm import __version__
from cfm.config import Settings
from cfm.domain import (
    ORDER_TRANSITIONS,
    PERMIT_TRANSITIONS,
    MaintenanceOrderStatus,
    WorkPermitStatus,
)
from cfm.main import create_app
from cfm.services.permits import PERMITTABLE_ORDER_STATUSES
from cfm.web import PINNED_MEDIA_TYPES, WEB_DIR, WEB_INDEX, pin_media_types

from .conftest import (
    ACTOR,
    APPROVER,
    build_app,
    create_asset,
    create_hierarchy,
    create_order,
    create_permit,
)

pytestmark = pytest.mark.anyio

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ORDER_ACTIONS = json.loads((WEB_DIR / "order-actions.json").read_text(encoding="utf-8"))
SHIPPED_FILES = sorted(path for path in WEB_DIR.rglob("*") if path.is_file())
SHIPPED_SCRIPTS = [path for path in SHIPPED_FILES if path.suffix == ".js"]


def inspection_app(tmp_path: Path) -> FastAPI:
    """An application built only to read its routes and schema back.

    Nothing here opens the database or the evidence directory, so the paths
    only have to be somewhere harmless.
    """
    return create_app(
        Settings(
            database_url=f"sqlite:///{(tmp_path / 'routes.db').as_posix()}",
            evidence_dir=tmp_path / "evidence",
        )
    )


# --------------------------------------------------------------------------
# Serving
# --------------------------------------------------------------------------


async def test_page_is_served_at_its_own_prefix(anon_client: AsyncClient) -> None:
    response = await anon_client.get(WEB_INDEX)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "Critical Facilities Manager" in body
    # The three views the issue asks for, and nothing pretending to be a login.
    # The markup names each one by the key of its sentence: the words are in
    # the language files.
    english = json.loads((WEB_DIR / "locales" / "en.json").read_text(encoding="utf-8"))
    for view, name in (
        ("tree", "Asset tree"),
        ("board", "Order board"),
        ("audit", "Audit timeline"),
    ):
        assert f'data-view="{view}" data-i18n="nav.{view}"' in body
        assert english[f"nav.{view}"] == name


async def test_root_redirects_to_the_page(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/")
    assert response.status_code == 307
    assert response.headers["location"] == WEB_INDEX


async def test_page_needs_no_token_but_the_api_still_does(anon_client: AsyncClient) -> None:
    """The shell loads unauthenticated; the data behind it does not."""
    assert (await anon_client.get(WEB_INDEX)).status_code == 200
    assert (await anon_client.get("/ui/app.js")).status_code == 200
    unauthenticated = await anon_client.get("/api/v1/assets")
    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["error_code"] == "auth.credentials_required"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/ui/app.js", "javascript"),
        ("/ui/api.js", "javascript"),
        ("/ui/i18n.js", "javascript"),
        ("/ui/locales/en.json", "application/json"),
        ("/ui/views/board.js", "javascript"),
        ("/ui/app.css", "text/css"),
        ("/ui/order-actions.json", "application/json"),
        ("/ui/permit-actions.json", "application/json"),
    ],
)
async def test_assets_carry_media_types_a_browser_will_execute(
    anon_client: AsyncClient, path: str, expected: str
) -> None:
    """Regression guard for the Windows ``.js`` -> ``text/plain`` registry mapping.

    Responses are served with ``nosniff``, and module scripts are subject to a
    strict media-type check with no sniffing fallback, so a wrong label here
    does not degrade the page -- it stops it running at all.
    """
    response = await anon_client.get(path)
    assert response.status_code == 200
    assert expected in response.headers["content-type"]
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.fixture
def platform_media_types() -> Iterator[None]:
    """Let a test corrupt the process-wide media-type table and put it back."""
    yield
    pin_media_types()


@pytest.mark.usefixtures("platform_media_types")
def test_pin_overrides_a_platform_mapping_that_would_break_the_page() -> None:
    """The pin must *override* the platform, not merely agree with it.

    Windows seeds :mod:`mimetypes` from the registry, where ``.js`` is
    commonly ``text/plain``. Reproduce exactly that mapping and show the pin
    wins, so the guarantee does not depend on which machine runs the suite.
    """
    mimetypes.add_type("text/plain", ".js")
    assert mimetypes.guess_type("app.js")[0] == "text/plain"

    pin_media_types()

    assert mimetypes.guess_type("app.js")[0] == "text/javascript"
    for suffix, media_type in PINNED_MEDIA_TYPES.items():
        assert mimetypes.guess_type(f"file{suffix}")[0] == media_type


async def test_every_shipped_file_is_reachable(anon_client: AsyncClient) -> None:
    assert SHIPPED_FILES, "the frontend directory is empty"
    for path in SHIPPED_FILES:
        route = path.relative_to(WEB_DIR).as_posix()
        response = await anon_client.get(f"/ui/{route}")
        assert response.status_code == 200, route


def test_every_shipped_file_is_declared_as_package_data() -> None:
    """A file the build does not ship is a file the deployed API cannot serve.

    Nothing generates this frontend, so the tree is the artefact; a new
    subdirectory or extension has to be added to ``package-data`` or it
    silently disappears from the wheel.
    """
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = pyproject["tool"]["setuptools"]["package-data"]["cfm"]
    for path in SHIPPED_FILES:
        # As setuptools reads a pattern: ``*`` stays inside one directory.
        route = PurePosixPath("web") / path.relative_to(WEB_DIR).as_posix()
        assert any(route.match(pattern) for pattern in patterns), route


async def test_config_reports_the_settings_the_page_cannot_guess(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/ui/config.json")
    assert response.status_code == 200
    payload = response.json()
    assert payload["api_prefix"] == "/api/v1"
    # The page shows whatever the running build reports, so this asserts the
    # wiring rather than a literal that every release would have to chase.
    assert payload["app_version"] == __version__
    assert payload["app_name"]


async def test_config_follows_a_relocated_api_prefix(database_url: str) -> None:
    """The page reads the prefix rather than hardcoding one, so this holds."""
    async with build_app(database_url, api_prefix="/api/v2") as application:
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://testserver") as web_client:
            response = await web_client.get("/ui/config.json")
            assert response.json()["api_prefix"] == "/api/v2"


async def test_frontend_can_be_switched_off(database_url: str) -> None:
    async with build_app(database_url, web_enabled=False) as application:
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://testserver") as bare_client:
            assert (await bare_client.get("/")).status_code == 404
            assert (await bare_client.get(WEB_INDEX)).status_code == 404
            assert (await bare_client.get("/ui/config.json")).status_code == 404
            assert (await bare_client.get("/api/v1/health")).status_code == 200


async def test_the_mount_does_not_shadow_the_api_problem_responses(
    anon_client: AsyncClient,
) -> None:
    """The frontend lives under its own prefix precisely so this stays true."""
    missing = await anon_client.get("/api/v1/does-not-exist")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")
    assert missing.json()["error_code"] == "api.http_error"

    unknown_asset = await anon_client.get("/ui/not-a-file.js")
    assert unknown_asset.status_code == 404


# --------------------------------------------------------------------------
# The API contract the order board depends on
# --------------------------------------------------------------------------


def test_order_actions_mirror_the_domain_state_machine() -> None:
    """The board offers exactly the transitions the domain allows.

    ``order-actions.json`` is the board's copy of
    :data:`cfm.domain.ORDER_TRANSITIONS`; this is what stops the copy drifting
    into offering a button the API would refuse, or hiding one it would accept.
    """
    statuses = {status.value for status in MaintenanceOrderStatus}
    assert set(ORDER_ACTIONS["statuses"]) == statuses
    assert set(ORDER_ACTIONS["actions"]) == statuses

    for status, allowed in ORDER_TRANSITIONS.items():
        offered = {action["to"] for action in ORDER_ACTIONS["actions"][status.value]}
        assert offered == {target.value for target in allowed}, status.value


def test_order_actions_point_at_endpoints_the_api_publishes(tmp_path: Path) -> None:
    """Every button on a card maps to a POST the API documents."""
    openapi = inspection_app(tmp_path).openapi()
    for actions in ORDER_ACTIONS["actions"].values():
        for action in actions:
            path = f"/api/v1/maintenance-orders/{{order_id}}/{action['path']}"
            assert path in openapi["paths"], path
            assert "post" in openapi["paths"][path], path


def _request_schema(openapi: dict[str, Any], path: str) -> dict[str, Any] | None:
    """The JSON body schema of a POST operation, or None when it takes no body."""
    body = openapi["paths"][path]["post"].get("requestBody")
    if body is None:
        return None
    schema = body["content"]["application/json"]["schema"]
    references = [schema["$ref"]] if "$ref" in schema else []
    references += [entry["$ref"] for entry in schema.get("anyOf", []) if "$ref" in entry]
    if not references:
        return None
    name = references[0].rsplit("/", 1)[-1]
    resolved: dict[str, Any] = openapi["components"]["schemas"][name]
    return resolved


def test_order_action_fields_match_the_request_schemas(tmp_path: Path) -> None:
    """Whatever a card asks the operator to type is what the endpoint expects.

    The board marks the completion note as required and the cancellation
    reason as optional; both claims are checked against the API's own schema
    rather than against a comment.
    """
    openapi = inspection_app(tmp_path).openapi()
    for actions in ORDER_ACTIONS["actions"].values():
        for action in actions:
            path = f"/api/v1/maintenance-orders/{{order_id}}/{action['path']}"
            schema = _request_schema(openapi, path)
            field = action.get("field")
            if field is None:
                assert schema is None, action["path"]
                continue
            assert schema is not None, action["path"]
            assert field["name"] in schema["properties"], action["path"]
            required = field["name"] in schema.get("required", [])
            assert required == field["required"], action["path"]


# --------------------------------------------------------------------------
# The API contract the permits on the board depend on
# --------------------------------------------------------------------------


def permit_actions() -> dict[str, Any]:
    """The board's table of permit actions, read when a test asks for it."""
    table: dict[str, Any] = json.loads(
        (WEB_DIR / "permit-actions.json").read_text(encoding="utf-8")
    )
    return table


def _assert_field_matches(schema: dict[str, Any] | None, field: Any, where: str) -> None:
    """The text a form asks for is the property its endpoint takes."""
    if field is None:
        assert schema is None, where
        return
    assert schema is not None, where
    assert field["name"] in schema["properties"], where
    assert (field["name"] in schema.get("required", [])) == field["required"], where


def test_permit_actions_mirror_the_domain_state_machine() -> None:
    """The board offers on a permit the transitions the domain allows.

    ``permit-actions.json`` is the board's copy of
    :data:`cfm.domain.PERMIT_TRANSITIONS`, as ``order-actions.json`` is its
    copy of the order transitions.
    """
    table = permit_actions()
    statuses = {status.value for status in WorkPermitStatus}
    assert set(table["actions"]) == statuses

    for status, allowed in PERMIT_TRANSITIONS.items():
        offered = {action["to"] for action in table["actions"][status.value]}
        assert offered == {target.value for target in allowed}, status.value


def test_permit_actions_match_the_endpoints_the_api_publishes(tmp_path: Path) -> None:
    """Each permit button maps to a POST the API documents, with its field."""
    openapi = inspection_app(tmp_path).openapi()
    for actions in permit_actions()["actions"].values():
        for action in actions:
            path = f"/api/v1/work-permits/{{permit_id}}/{action['path']}"
            assert "post" in openapi["paths"].get(path, {}), path
            _assert_field_matches(_request_schema(openapi, path), action.get("field"), path)


def test_the_permit_request_matches_the_api(tmp_path: Path) -> None:
    """The request is offered on the orders that take one, and sends a scope."""
    request = permit_actions()["request"]
    assert set(request["orderStatuses"]) == {status.value for status in PERMITTABLE_ORDER_STATUSES}
    assert set(request["orderStatuses"]) <= set(ORDER_ACTIONS["statuses"])

    openapi = inspection_app(tmp_path).openapi()
    schema = _request_schema(openapi, "/api/v1/work-permits")
    _assert_field_matches(schema, request["field"], "request")
    assert schema is not None
    # The board sends the order and the field, and nothing else is required.
    assert set(schema["required"]) == {"order_id", request["field"]["name"]}


async def test_permit_actions_name_who_may_take_them(client: AsyncClient) -> None:
    """``by`` says whether the requester or another user takes an action.

    Each action is sent once by the requester and once by another engineer,
    each time to a fresh permit. The API accepts the one that the table would
    offer to that user and refuses the other with 409.
    """
    hierarchy = await create_hierarchy(client)
    asset = await create_asset(client, hierarchy["room"]["id"], status="operational")
    order = await create_order(client, asset["id"])
    scheduled = await client.post(
        f"/api/v1/maintenance-orders/{order['id']}/schedule", headers=ACTOR
    )
    assert scheduled.status_code == 200, scheduled.text

    async def permit_at(status: str) -> dict[str, Any]:
        permit = await create_permit(client, order["id"])
        if status == "issued":
            issued = await client.post(
                f"/api/v1/work-permits/{permit['id']}/issue", headers=APPROVER
            )
            assert issued.status_code == 200, issued.text
        return permit

    table = permit_actions()
    seen = set()
    for status in ("requested", "issued"):
        for action in table["actions"][status]:
            by = action.get("by", "anyone")
            seen.add(by)
            field = action.get("field")
            body = None if field is None else {field["name"]: "Said on the board."}
            for headers, offered in (
                (ACTOR, by in {"requester", "anyone"}),
                (APPROVER, by in {"other", "anyone"}),
            ):
                permit = await permit_at(status)
                response = await client.post(
                    f"/api/v1/work-permits/{permit['id']}/{action['path']}",
                    json=body,
                    headers=headers,
                )
                expected = 200 if offered else 409
                assert response.status_code == expected, (action["path"], response.text)
                if offered:
                    assert response.json()["status"] == action["to"], action["path"]
    assert seen == {"requester", "other", "anyone"}


async def test_the_views_read_only_endpoints_that_exist(client: AsyncClient) -> None:
    """Every list the three views load answers with the envelope they expect."""
    for path in (
        "/api/v1/locations",
        "/api/v1/assets",
        "/api/v1/maintenance-orders",
        "/api/v1/work-permits",
    ):
        response = await client.get(path, params={"limit": 200, "offset": 0})
        assert response.status_code == 200, path
        assert set(response.json()) == {"items", "total", "limit", "offset"}, path

    audit = await client.get("/api/v1/audit-entries", params={"limit": 50, "offset": 0})
    assert audit.status_code == 200
    assert set(audit.json()) == {"items", "total", "limit", "offset"}

    me = await client.get("/api/v1/me")
    assert me.status_code == 200
    # The board decides whether to offer any action at all from this field.
    assert me.json()["role"] in {"viewer", "engineer", "admin"}


# --------------------------------------------------------------------------
# What the shipped JavaScript is allowed to do
# --------------------------------------------------------------------------


@pytest.mark.parametrize("script", SHIPPED_SCRIPTS, ids=lambda path: path.name)
def test_shipped_scripts_parse_as_modules(script: Path, tmp_path: Path) -> None:
    """Nothing else parses this code before a browser does, so parse it here.

    The file is copied to a ``.mjs`` name first, and that detail is the whole
    point: ``node --check`` treats a ``.js`` file as CommonJS, and on a file
    that turns out to contain ``import`` or ``export`` it exits 0 without
    parsing anything at all. Pointing it straight at these modules would be a
    check that can never fail.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is unavailable; nothing here can parse the modules")
    copy = tmp_path / f"{script.stem}.mjs"
    copy.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
    # Fixed argument list, absolute interpreter path, no shell.
    result = subprocess.run(  # noqa: S603
        [node, "--check", str(copy)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "sink", [".innerHTML", ".outerHTML", "eval(", "new Function(", "document.write("]
)
def test_frontend_never_turns_api_text_into_markup(sink: str) -> None:
    """The page claims every API string reaches it as a text node. Hold it to that.

    Location names, order titles, and problem details all come from the API
    and all end up on screen; if any of them were assigned as HTML, a stored
    string would become executable markup.
    """
    for path in SHIPPED_SCRIPTS:
        assert sink not in path.read_text(encoding="utf-8"), f"{path.name} uses {sink}"


def test_frontend_module_imports_resolve() -> None:
    """No bundler checks these paths, so the suite does.

    A mistyped relative import is invisible until a browser refuses to load
    the module, which no Python test would otherwise notice.
    """
    pattern = 'from "'
    for path in SHIPPED_SCRIPTS:
        for line in path.read_text(encoding="utf-8").splitlines():
            index = line.find(pattern)
            if index == -1:
                continue
            target = line[index + len(pattern) :].split('"')[0]
            if not target.startswith("."):
                continue
            assert (path.parent / target).resolve().is_file(), f"{path.name} -> {target}"


# --------------------------------------------------------------------------
# What the token form may send
# --------------------------------------------------------------------------


class TokenFormControls(HTMLParser):
    """The attributes of every control inside the token form, in page order."""

    def __init__(self) -> None:
        super().__init__()
        self.inside = False
        self.controls: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self.inside = attributes.get("id") == "token-form"
        elif self.inside and tag in {"button", "input", "select", "textarea"}:
            self.controls.append(attributes)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False


def test_no_control_of_the_token_form_has_a_name() -> None:
    """A control without a name is left out of what a form sends.

    The page reads the token from its field by id and sends it in a header.
    A form that the browser sends itself puts each named control into the
    query of the address, where the history of the browser and the access log
    of the server keep it. So the token field has no name, and neither has any
    other control of that form.
    """
    page = TokenFormControls()
    page.feed((WEB_DIR / "index.html").read_text(encoding="utf-8"))
    fields = [control for control in page.controls if control.get("id") == "token-input"]
    assert len(fields) == 1, "the token form has lost its field"
    named = [control["name"] for control in page.controls if "name" in control]
    assert named == [], f"the token form would send {named}"
