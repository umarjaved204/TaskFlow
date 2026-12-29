"""Which values can be stored as JSON. Python and Postgres each accept some the other refuses."""

import json
import re

MAX_BYTES = 256 * 1024
# Pydantic cannot write a response nested more than about 100 levels deep, wrapper included.
MAX_DEPTH = 64

_TOO_DEEP = f"nested more than {MAX_DEPTH} levels deep"
# As the encoder writes it. After an odd number of backslashes it is only that text.
_NUL = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")


class InvalidJsonError(ValueError):
    pass


class JsonTooLargeError(Exception):
    """Not a ValueError: Pydantic would report that as an invalid field, not as too large."""


def check_json(value: object) -> None:
    """Raise InvalidJsonError unless Postgres can store the value and return it unchanged.

    Raises JsonTooLargeError if it is too large, before the slower checks.
    """
    try:
        # Written in C, so much quicker than looking at each value here.
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        size = len(text.encode())
    except UnicodeEncodeError:
        raise InvalidJsonError("text must be valid Unicode") from None
    except RecursionError:
        raise InvalidJsonError(_TOO_DEEP) from None
    except ValueError:
        raise InvalidJsonError("NaN and infinite numbers are not JSON") from None
    except TypeError as error:
        raise InvalidJsonError(str(error)) from None
    _limit(size)
    if _NUL.search(text):
        raise InvalidJsonError("text must not contain NUL characters")
    # One level at a time, without recursion.
    level = [value]
    for _ in range(MAX_DEPTH):
        containers = [item for item in level if isinstance(item, (dict, list, tuple))]
        for item in containers:
            if isinstance(item, dict) and not all(isinstance(key, str) for key in item):
                raise InvalidJsonError("object keys must be text")
        level = [
            child
            for item in containers
            for child in (item.values() if isinstance(item, dict) else item)
        ]
        if not level:
            return
    raise InvalidJsonError(_TOO_DEEP)


def check_size(value: object) -> None:
    """Raise JsonTooLargeError if a value that passed check_json is over the limit."""
    _limit(len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()))


def _limit(size: int) -> None:
    if size > MAX_BYTES:
        raise JsonTooLargeError(f"{size} bytes of JSON; the limit is {MAX_BYTES}")
