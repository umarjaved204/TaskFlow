from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from taskflow.services.api_keys import authenticate

_bearer = HTTPBearer(auto_error=False, description="An application's API key")


def _current_application(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> UUID:
    if credentials is not None:
        with Session(request.app.state.engine) as session:
            application_id = authenticate(session, credentials.credentials)
        if application_id is not None:
            return application_id
    # One answer for every case, so a caller cannot tell a revoked key from an unknown one.
    raise HTTPException(401, "Invalid API key.", headers={"WWW-Authenticate": "Bearer"})


# The only source of the application's identity. Never take it from the request itself.
CurrentApplication = Annotated[UUID, Depends(_current_application)]
