import asyncio
from contextlib import suppress

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Well above the payload limit, because escapes such as \u00e9 and indentation take more room.
MAX_BODY_BYTES = 1024 * 1024
# Names, settings and passwords. A password of 1,024 characters can take 12 KB in escapes.
MAX_ADMIN_BODY_BYTES = 16 * 1024
BODY_SECONDS = 30.0


class BodyLimitMiddleware:
    """Stop reading a request body once it is too large or takes too long, instead of holding all of
    it in memory. This counts what arrives, so it does not depend on a Content-Length.

    If the answer comes before the end of the body, the rest is read and thrown away for as long as
    a body may take, and then the connection is closed. Closing it at once could cost the client the
    answer, and Uvicorn alone might never close it.

    FastAPI's max_body_size does this too, but answers in plain text and outside our request log.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_admin = scope["path"].startswith("/api/admin/")
        limit = MAX_ADMIN_BODY_BYTES if is_admin else MAX_BODY_BYTES
        headers = Headers(scope=scope)
        has_body = headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in headers
        size = 0
        complete = not has_body
        closing = False
        deadline = asyncio.get_running_loop().time() + BODY_SECONDS

        async def limited_receive() -> Message:
            nonlocal size, complete
            if complete:  # what follows is only the news that the client has gone
                return await receive()
            try:
                async with asyncio.timeout_at(deadline):
                    message = await receive()
            except TimeoutError:
                text = f"The request body did not arrive within {BODY_SECONDS:g} seconds."
                raise HTTPException(408, text) from None
            complete = not message.get("more_body", False)
            size += len(message.get("body", b""))
            if size > limit:
                raise HTTPException(413, f"The request body is over {limit} bytes.")
            return message

        async def send_and_close(message: Message) -> None:
            nonlocal closing
            if message["type"] == "http.response.start" and not complete:
                closing = True
                MutableHeaders(scope=message)["Connection"] = "close"
            elif closing and not message.get("more_body", False):
                await send({**message, "more_body": True})  # all of the answer, but not its end
                await throw_away()
                message = {"type": "http.response.body", "body": b"", "more_body": False}
            await send(message)

        async def throw_away() -> None:
            with suppress(TimeoutError):
                async with asyncio.timeout_at(deadline):
                    while (await receive()).get("more_body", False):
                        pass

        await self.app(scope, limited_receive, send_and_close)
