"""Serves the built dashboard and the API docs, on the same address as the API."""

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
    "frame-ancestors 'none'"
)
# Swagger UI sets styles in its markup and has icons in its CSS. Scripts stay as strict: /docs has
# the dashboard's address, so any script on it could act as the admin.
_DOCS_POLICY = _POLICY.replace("style-src 'self'", "style-src 'self' 'unsafe-inline'").replace(
    "img-src 'self'", "img-src 'self' data:"
)
HEADERS = {
    "Content-Security-Policy": _POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class Dashboard(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        # Their names contain a hash of their content.
        is_asset = scope["path"].startswith("/assets/")
        is_docs = scope["path"] == "/docs"
        try:
            response = await super().get_response("docs.html" if is_docs else path, scope)
        except HTTPException as error:
            if error.status_code != 404 or is_asset:
                raise
            # The address of a screen. The dashboard itself reads it.
            response = await super().get_response("index.html", scope)
        response.headers.update(HEADERS)
        if is_docs:
            response.headers["Content-Security-Policy"] = _DOCS_POLICY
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
