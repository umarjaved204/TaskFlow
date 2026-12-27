from hmac import compare_digest
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from taskflow.db.models import AdminSession
from taskflow.services.admin_sessions import find_session

COOKIE = "taskflow_admin"


def check_origin(request: Request) -> None:
    """Refuse requests that a page of another site makes with the admin's browser."""
    if request.headers.get("Origin") not in request.app.state.admin_origins:
        raise HTTPException(403, "Requests from this origin are not allowed.")


def require_admin(
    request: Request,
    token: Annotated[str | None, Cookie(alias=COOKIE)] = None,
    csrf_token: Annotated[
        str | None,
        Header(alias="X-CSRF-Token", description="From the session; needed to change anything"),
    ] = None,
) -> AdminSession:
    """Every admin route but signing in goes through this. It never looks at API keys."""
    password = request.app.state.admin_password
    found = None
    if token is not None and password is not None:
        with Session(request.app.state.engine) as session:
            found = find_session(session, token, password)
    if found is None:
        raise HTTPException(401, "Sign in first.")
    if request.method not in ("GET", "HEAD"):
        check_origin(request)
        if not compare_digest((csrf_token or "").encode(), found.csrf_token.encode()):
            raise HTTPException(403, "The CSRF token is missing or wrong.")
    return found


CurrentAdmin = Annotated[AdminSession, Depends(require_admin)]
