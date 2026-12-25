from collections.abc import Callable
from typing import Any
from uuid import UUID

type Handler = Callable[[Any, UUID, int], object]

handlers: dict[str, Handler] = {}


def task[H: Handler](name: str) -> Callable[[H], H]:
    """Register a function to run the jobs submitted under this task name.

    It is called with the payload, the job ID and the attempt number, and returns a JSON value.
    """

    def register(handler: H) -> H:
        if name in handlers:
            raise ValueError(f"There are two handlers for the task {name!r}.")
        handlers[name] = handler
        return handler

    return register
