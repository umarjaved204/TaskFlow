from typing import Any

import pytest

from taskflow.domain.json_values import (
    MAX_BYTES,
    MAX_DEPTH,
    InvalidJsonError,
    JsonTooLargeError,
    check_json,
    check_size,
)


def nested(depth: int) -> list[Any]:
    value: list[Any] = []
    for _ in range(depth - 1):
        value = [value]
    return value


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        1,
        1.5,
        "é",
        "\\u0000 as plain text",
        [],
        {"a": [1, {"b": None}]},
        nested(MAX_DEPTH),
    ],
)
def test_ordinary_json_is_accepted(value: object) -> None:
    check_json(value)


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        [{"a": float("-inf")}],
        "nul \x00",
        {"nul \x00": 1},
        "half a pair \ud800",
        {1: "number as key"},
        {1, 2},
        b"bytes",
        object(),
        nested(MAX_DEPTH + 1),
        nested(100_000),
    ],
    ids=lambda value: type(value).__name__,
)
def test_values_that_cannot_be_stored_are_refused(value: object) -> None:
    with pytest.raises(InvalidJsonError):
        check_json(value)


def test_the_size_limit_counts_utf8_bytes() -> None:
    check_size("x" * (MAX_BYTES - 2))  # the quotes make up the difference
    check_size("é" * (MAX_BYTES // 2 - 1))
    for too_large in ("x" * (MAX_BYTES - 1), "é" * (MAX_BYTES // 2)):
        with pytest.raises(JsonTooLargeError):
            check_size(too_large)
