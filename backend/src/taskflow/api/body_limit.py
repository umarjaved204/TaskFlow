from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Well above the payload limit, because escapes such as \u00e9 take more room on the wire.
MAX_BODY_BYTES = 1024 * 1024


class BodyLimitMiddleware:
    """Stop reading a request body once it is too large, instead of holding all of it in memory.

    FastAPI's max_body_size does this too, but answers in plain text and outside our request log.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        size = 0

        async def limited_receive() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_BODY_BYTES:
                raise HTTPException(413, f"The request body is over {MAX_BODY_BYTES} bytes.")
            return message

        await self.app(scope, limited_receive, send)
