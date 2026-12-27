from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from taskflow.domain.json_values import JsonTooLargeError
from taskflow.services.errors import (
    ConflictError,
    IdempotencyKeyReusedError,
    NotFoundError,
    TooManyAttemptsError,
)


class ErrorDetail(BaseModel):
    field: str
    message: str


class Error(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] | None = None


class ErrorBody(BaseModel):
    """The body of every API error."""

    error: Error


def error_response(
    status: int,
    message: str,
    *,
    code: str | None = None,
    details: list[ErrorDetail] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    error = Error(code=code or HTTPStatus(status).name.lower(), message=message, details=details)
    body = ErrorBody(error=error).model_dump(exclude_none=True)
    return JSONResponse(body, status_code=status, headers=headers)


def invalid_request(details: list[ErrorDetail]) -> JSONResponse:
    message = "The request is not valid."
    return error_response(422, message, code="validation_failed", details=details)


def install(app: FastAPI) -> None:
    """Unhandled exceptions are not covered here: RequestLogMiddleware answers those."""

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> JSONResponse:
        # FastAPI's answer to a body that is not UTF-8, is nested too deeply or has a huge number.
        if error.status_code == 400 and isinstance(error.__cause__, ValueError | RecursionError):
            return invalid_request([ErrorDetail(field="body", message="Cannot be read as JSON")])
        if error.status_code == 413:
            return error_response(413, error.detail, code="too_large")
        return error_response(error.status_code, error.detail, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # Pydantic also reports the rejected input. Leave it out: it can be a whole payload.
        details = [
            ErrorDetail(field=".".join(map(str, item["loc"])), message=item["msg"])
            for item in error.errors()
        ]
        return invalid_request(details)

    @app.exception_handler(JsonTooLargeError)
    async def too_large(_: Request, error: JsonTooLargeError) -> JSONResponse:
        return error_response(413, f"The payload is too large: {error}.", code="too_large")

    @app.exception_handler(NotFoundError)
    async def not_found(_: Request, error: NotFoundError) -> JSONResponse:
        return error_response(404, str(error))

    @app.exception_handler(ConflictError)
    async def conflict(_: Request, error: ConflictError) -> JSONResponse:
        return error_response(409, str(error), code=error.code)

    @app.exception_handler(IdempotencyKeyReusedError)
    async def key_reused(_: Request, error: IdempotencyKeyReusedError) -> JSONResponse:
        return error_response(422, str(error), code="idempotency_key_reused")

    @app.exception_handler(TooManyAttemptsError)
    async def too_many_attempts(_: Request, error: TooManyAttemptsError) -> JSONResponse:
        return error_response(429, str(error))
