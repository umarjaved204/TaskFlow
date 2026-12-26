import pytest

from taskflow.domain.retry import retry_delay


def delays(failure_count: int, max_retries: int = 20) -> list[float]:
    """Many random delays for the default settings."""
    found = [
        retry_delay(
            failure_count, max_retries=max_retries, initial_delay=5, multiplier=2, max_delay=900
        )
        for _ in range(2000)
    ]
    return [delay for delay in found if delay is not None]


@pytest.mark.parametrize(
    ("failure_count", "ceiling"),
    [(1, 5), (2, 10), (3, 20), (4, 40), (5, 80), (8, 640), (9, 900), (20, 900)],
)
def test_delays_spread_from_half_the_ceiling_to_the_ceiling(
    failure_count: int, ceiling: float
) -> None:
    found = delays(failure_count)
    assert len(found) == 2000
    assert ceiling / 2 <= min(found) < ceiling * 0.55
    assert ceiling * 0.95 < max(found) <= ceiling


def test_the_largest_settings_do_not_overflow() -> None:
    delay = retry_delay(20, max_retries=20, initial_delay=3600, multiplier=10, max_delay=86400)
    assert delay is not None
    assert 43200 <= delay <= 86400


def test_there_is_no_delay_once_the_retries_are_used_up() -> None:
    assert delays(2, max_retries=2)
    assert delays(3, max_retries=2) == []
    assert delays(1, max_retries=0) == []
