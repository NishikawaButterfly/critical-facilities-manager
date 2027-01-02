"""HEAD answered as GET, at every address and by one rule.

The application below this middleware never sees a HEAD: it gets the same
request as a GET. So HEAD takes the same route, passes the same checks in the
same order, counts the same failures and gets the same status and headers.
Left to the router, a HEAD is a second choice for a route that names GET
alone: a mount that covers the address, such as the files of the page at
``/ui``, takes it first. Without such a mount FastAPI 0.170 answers it as the
GET, and FastAPI 0.168 answers 405.

The server keeps its own view of the request, whose method is still HEAD. It
drops the body, as HTTP asks, and writes HEAD in its access log.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send


class HeadAsGetMiddleware:
    """Hand a HEAD request to the application as a GET."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "HEAD":
            # A copy, so that the server still knows that the client sent HEAD.
            scope = {**scope, "method": "GET"}
        await self.app(scope, receive, send)
