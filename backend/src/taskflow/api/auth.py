from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from taskflow.services.api_keys import Caller, authenticate

_bearer = HTTPBearer(auto_error=False, description="An application's API key")


def _caller(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Caller:
    if credentials is not None:
        with Session(request.app.state.engine) as session:
            caller = authenticate(session, credentials.credentials)
        if caller is not None:
            return caller
    # One answer for every case, so a caller cannot tell a revoked key from an unknown one.
    raise HTTPException(401, "Invalid API key.", headers={"WWW-Authenticate": "Bearer"})


def _current_application(caller: Annotated[Caller, Depends(_caller)]) -> UUID:
    return caller.application_id


def _current_actor(caller: Annotated[Caller, Depends(_caller)]) -> str:
    return caller.actor


# The only source of the application's identity. Never take it from the request itself.
CurrentApplication = Annotated[UUID, Depends(_current_application)]
# Who is asking, for the audit log. Both come from one look at the key.
CurrentActor = Annotated[str, Depends(_current_actor)]
