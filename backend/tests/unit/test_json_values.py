import json
import time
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


def test_a_value_as_deep_as_allowed_may_not_hold_another() -> None:
    value = nested(MAX_DEPTH)
    innermost = value
    while innermost:
        innermost = innermost[0]
    innermost.append(1)
    with pytest.raises(InvalidJsonError, match="64 levels"):
        check_json(value)


def test_backslashes_before_a_nul_do_not_hide_it() -> None:
    check_json("\\\\u0000")
    for hidden in ("\\\x00", "\\\\\x00", "\\u0000\x00"):
        with pytest.raises(InvalidJsonError, match="NUL"):
            check_json(hidden)


def test_many_small_values_are_refused_about_as_fast_as_they_are_written() -> None:
    """Looking at each of them in Python took 30 times as long, and every request waited."""
    value: list[Any] = [[] for _ in range(340_000)]  # a megabyte on the wire

    def seconds(refuse: bool) -> float:
        started = time.perf_counter()
        if refuse:
            with pytest.raises(JsonTooLargeError):
                check_json(value)
        else:
            json.dumps(value)
        return time.perf_counter() - started

    assert min(seconds(True) for _ in range(3)) < 8 * min(seconds(False) for _ in range(3))
