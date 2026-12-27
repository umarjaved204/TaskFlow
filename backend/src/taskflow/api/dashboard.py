"""Serves the built dashboard, on the same address as the API."""

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

# On the dashboard only: /docs loads its scripts from a CDN.
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class Dashboard(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        # Their names contain a hash of their content.
        is_asset = scope["path"].startswith("/assets/")
        try:
            response = await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404 or is_asset:
                raise
            # The address of a screen. The dashboard itself reads it.
            response = await super().get_response("index.html", scope)
        response.headers.update(HEADERS)
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if is_asset else "no-cache"
        )
        return response


def install(app: FastAPI, directory: str) -> None:
    """Answer what no route matches. A mount at / would also take over the API's own 405s."""
    dashboard = Dashboard(directory=directory)
    not_found = app.router.default

    async def fallback(scope: Scope, receive: Receive, send: Send) -> None:
        is_page = scope["type"] == "http" and scope["method"] in ("GET", "HEAD")
        is_api = scope["path"] == "/api" or scope["path"].startswith("/api/")
        await (dashboard if is_page and not is_api else not_found)(scope, receive, send)

    app.router.default = fallback
