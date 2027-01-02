"""RFC 9457 problem responses and application-wide exception handlers."""

from __future__ import annotations

import logging
from http import HTTPMethod
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match, Mount

from .errors import DomainError, RateLimitedError, RequestBodyTooLargeError
from .evidence import EvidenceStoreError

logger = logging.getLogger(__name__)

PROBLEM_TYPE = "https://github.com/NishikawaButterfly/critical-facilities-manager#problem-details"
PROBLEM_MEDIA_TYPE = "application/problem+json"
UNAUTHORIZED_STATUS = 401
METHOD_NOT_ALLOWED_STATUS = 405


def problem_response(
    request: Request,
    *,
    status: int,
    title: str,
    detail: str,
    error_code: str,
    invalid_params: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": PROBLEM_TYPE,
        "title": title,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "error_code": error_code,
    }
    if invalid_params:
        body["invalid_params"] = invalid_params
    response_headers = dict(headers) if headers else {}
    if status == UNAUTHORIZED_STATUS:
        response_headers.setdefault("WWW-Authenticate", "Bearer")
    return JSONResponse(
        body,
        status_code=status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=response_headers or None,
    )


async def _handle_domain_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, DomainError):  # pragma: no cover - registration guarantees the type
        raise exc
    headers: dict[str, str] | None = None
    if isinstance(exc, RateLimitedError):
        headers = {"Retry-After": str(exc.retry_after_seconds)}
    return problem_response(
        request,
        status=exc.status_code,
        title=exc.title,
        detail=exc.detail,
        error_code=exc.error_code,
        headers=headers,
    )


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # pragma: no cover
        raise exc
    invalid_params = [
        {
            "name": ".".join(str(part) for part in error["loc"]),
            "reason": str(error["msg"]),
        }
        for error in exc.errors()
    ]
    return problem_response(
        request,
        status=422,
        title="Request validation failed",
        detail="One or more request fields are invalid.",
        error_code="api.validation_failed",
        invalid_params=invalid_params,
    )


def _methods_taken(request: Request, named: str) -> str:
    """The methods that the address of a 405 takes, as its ``Allow`` header lists them.

    ``named`` is the list of whoever refused the method. The router names the
    methods of the first route that matches the path, and several routes can
    share one path, so every route is asked. A mount matches with any method and
    leaves the refusal to what is mounted: when that refuses, ``named`` is its list.
    """
    methods = {method.strip() for method in named.split(",") if method.strip()}
    # Not the scope of the request: in a mount, its root path is that of the mount.
    asked = {
        "type": "http",
        "path": request.scope["path"],
        "root_path": request.scope.get("app_root_path", request.scope.get("root_path", "")),
        "headers": request.scope["headers"],
    }
    routes = [route for route in request.app.routes if not isinstance(route, Mount)]
    for method in HTTPMethod:
        scope = {**asked, "method": method.value}
        if any(route.matches(scope)[0] is Match.FULL for route in routes):
            methods.add(method.value)
    if "GET" in methods:
        # See cfm.head: HEAD is taken wherever GET is, whatever the route says.
        methods.add("HEAD")
    return ", ".join(sorted(methods))


def _carried_headers(request: Request, exc: StarletteHTTPException) -> dict[str, str]:
    """The headers of an HTTP error, without those that the problem response sets itself."""
    headers = dict(Headers(exc.headers or {}))
    for name in ("content-length", "content-type"):
        headers.pop(name, None)
    if exc.status_code == UNAUTHORIZED_STATUS:
        headers.pop("www-authenticate", None)
    if exc.status_code == METHOD_NOT_ALLOWED_STATUS:
        headers["allow"] = _methods_taken(request, headers.get("allow", ""))
    return headers


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # pragma: no cover
        raise exc
    return problem_response(
        request,
        status=exc.status_code,
        title="HTTP error",
        detail=str(exc.detail),
        error_code="api.http_error",
        headers=_carried_headers(request, exc),
    )


async def _handle_request_too_large(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestBodyTooLargeError):  # pragma: no cover
        raise exc
    return problem_response(
        request,
        status=exc.status_code,
        title=exc.title,
        detail=str(exc.detail),
        error_code=exc.error_code,
    )


async def _handle_evidence_store_error(request: Request, exc: Exception) -> JSONResponse:
    # The reason has a path of the server, and /health answers anybody.
    logger.error("%s", exc)
    return problem_response(
        request,
        status=503,
        title="Evidence store unavailable",
        detail="The evidence directory cannot take a file and give it back. "
        "The log of the service says why.",
        error_code="evidence.store_unavailable",
    )


def register_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _handle_domain_error)
    app.add_exception_handler(EvidenceStoreError, _handle_evidence_store_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    # Registered on the specific class so the oversized-upload abort keeps
    # its own error code instead of the generic HTTP one.
    app.add_exception_handler(RequestBodyTooLargeError, _handle_request_too_large)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
