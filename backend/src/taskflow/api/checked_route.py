from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute


class CheckedRoute(APIRoute):
    """Asks who is calling before it reads the request body.

    FastAPI alone reads and parses the body first, on the thread that serves every request, and only
    then runs the dependencies. Give a router a subclass of this as its route_class.
    """

    @staticmethod
    async def check(request: Request) -> None:
        """Raise an HTTPException to refuse the request. Do blocking work in a thread."""
        raise NotImplementedError

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def check_and_handle(request: Request) -> Response:
            await self.check(request)
            return await handle(request)

        return check_and_handle
