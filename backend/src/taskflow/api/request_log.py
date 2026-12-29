import logging
import time
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from taskflow.api.errors import error_response
from taskflow.observability.logs import log_context

logger = logging.getLogger(__name__)


class RequestLogMiddleware:
    """Give each request an ID and log one line for it.

    Never logs headers, bodies or query strings: they can hold credentials and payloads.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        status: int | None = None

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                if scope["path"].startswith("/api/admin/"):
                    # Here, because this sees every answer, also errors and refused bodies.
                    headers["Cache-Control"] = "no-store"
            await send(message)

        started = time.perf_counter()
        with log_context(request_id=request_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception:
                # Answered here, not by Starlette, so that the error carries the request ID.
                logger.exception("Unhandled error")
                if status is not None:
                    raise
                response = error_response(500, "Internal server error.")
                await response(scope, receive, send_with_id)
            finally:
                fields = {
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                }
                logger.info("Request finished", extra={"fields": fields})
