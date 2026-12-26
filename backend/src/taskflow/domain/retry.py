import random


def retry_delay(
    failure_count: int,
    *,
    max_retries: int,
    initial_delay: float,
    multiplier: float,
    max_delay: float,
) -> float | None:
    """Seconds to wait before the next attempt, or None if there are no retries left.

    failure_count includes the failure being handled. The wait is random, between half of its
    ceiling and all of it, so jobs that failed together do not all come back together.
    """
    if failure_count > max_retries:
        return None
    ceiling = min(max_delay, initial_delay * multiplier ** (failure_count - 1))
    return random.uniform(ceiling / 2, ceiling)  # noqa: S311
