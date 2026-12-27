from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from taskflow.db.models import LoginThrottle
from taskflow.services.errors import TooManyAttemptsError
from taskflow.services.login_throttle import clear_attempts, count_attempt


@pytest.fixture(autouse=True)
def no_attempts(engine: Engine) -> Iterator[None]:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE login_throttle"))
    yield


def attempt(engine: Engine, address: str) -> bool:
    try:
        with Session(engine) as session, session.begin():
            count_attempt(session, address)
    except TooManyAttemptsError:
        return False
    return True


def counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        rows = connection.execute(select(LoginThrottle.key, LoginThrottle.attempts))
        return {row.key: row.attempts for row in rows}


def test_attempts_sent_together_cannot_pass_the_limit(engine: Engine) -> None:
    together = Barrier(12)

    def go(_: int) -> bool:
        together.wait(10)
        return attempt(engine, "a")

    with ThreadPoolExecutor(12) as pool:
        assert sum(pool.map(go, range(12))) == 5


def test_a_blocked_address_uses_up_nothing_more(engine: Engine) -> None:
    assert [attempt(engine, "a") for _ in range(8)] == [True] * 5 + [False] * 3
    assert counts(engine) == {"address:a": 5, "overall": 5}
    assert attempt(engine, "b")


def test_the_overall_limit_covers_many_addresses(engine: Engine) -> None:
    allowed = [attempt(engine, f"10.0.0.{number}") for number in range(103)]
    assert allowed == [True] * 100 + [False] * 3
    assert len(counts(engine)) == 101  # refused addresses leave no rows


def test_attempts_count_again_after_the_window(engine: Engine) -> None:
    for _ in range(6):
        attempt(engine, "a")
    for minutes, allowed in ((14, False), (2, True)):
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE login_throttle"
                    " SET window_started_at = window_started_at - make_interval(mins => :m)"
                ),
                {"m": minutes},
            )
        assert attempt(engine, "a") is allowed
    assert counts(engine) == {"address:a": 1, "overall": 1}


def test_success_clears_that_address_and_old_ones_only(engine: Engine) -> None:
    for address in ("old", "a", "b"):
        attempt(engine, address)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE login_throttle SET window_started_at = now() - interval '16 minutes'"
                " WHERE key = 'address:old'"
            )
        )
    with Session(engine) as session, session.begin():
        clear_attempts(session, "a")
    assert counts(engine) == {"address:b": 1, "overall": 3}
