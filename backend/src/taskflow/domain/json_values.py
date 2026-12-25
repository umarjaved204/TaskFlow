"""Which values can be stored as JSON. Python and Postgres each accept some the other refuses."""

import json
import math

MAX_BYTES = 256 * 1024
# Pydantic cannot write a response nested more than about 100 levels deep, wrapper included.
MAX_DEPTH = 64


class InvalidJsonError(ValueError):
    pass


class JsonTooLargeError(ValueError):
    pass


def check_json(value: object) -> None:
    """Raise InvalidJsonError unless Postgres can store the value and return it unchanged."""
    # A loop, not recursion, so a deeply nested value cannot exhaust the stack.
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise InvalidJsonError(f"nested more than {MAX_DEPTH} levels deep")
        if isinstance(item, str):
            _check_text(item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise InvalidJsonError("NaN and infinite numbers are not JSON")
        elif isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise InvalidJsonError("object keys must be text")
                _check_text(key)
                stack.append((child, depth + 1))
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif item is not None and not isinstance(item, int):  # bool is an int
            raise InvalidJsonError(f"{type(item).__name__} is not a JSON type")


def _check_text(text: str) -> None:
    if "\x00" in text:
        raise InvalidJsonError("text must not contain NUL characters")
    try:
        text.encode()
    except UnicodeEncodeError:
        raise InvalidJsonError("text must be valid Unicode") from None


def check_size(value: object) -> None:
    """Raise JsonTooLargeError if a value that passed check_json is over the limit."""
    size = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
    if size > MAX_BYTES:
        raise JsonTooLargeError(f"{size} bytes of JSON; the limit is {MAX_BYTES}")
