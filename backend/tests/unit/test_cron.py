from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from taskflow.domain.cron import InvalidCronError, next_run

NEW_YORK = "America/New_York"  # in 2027, the clocks change on March 14 and November 7


def runs(cron: str, timezone: str, after: str, count: int) -> list[str]:
    """The next run times in UTC, written like the "after" time: 2027-03-13T12:00."""
    moment, found = datetime.fromisoformat(after).replace(tzinfo=UTC), []
    for _ in range(count):
        moment = next_run(cron, timezone, moment)
        found.append(f"{moment:%Y-%m-%dT%H:%M}")
    return found


def test_the_timezone_decides_the_time_of_day() -> None:
    assert runs("30 9 * * *", "UTC", "2027-01-01T09:30", 1) == ["2027-01-02T09:30"]
    assert runs("30 9 * * MON", "Asia/Kolkata", "2027-01-01T00:00", 1) == ["2027-01-04T04:00"]
    assert runs("0 0 29 2 *", "UTC", "2027-01-01T00:00", 2) == [
        "2028-02-29T00:00",
        "2032-02-29T00:00",
    ]


def test_older_timezone_names_work_everywhere() -> None:
    # Debian's own timezone data leaves them out, so this needs the tzdata package.
    old, new = (runs("0 9 * * *", name, "2027-01-01T00:00", 1) for name in ("US/Eastern", NEW_YORK))
    assert old == new


def test_a_daily_run_that_the_clocks_skip_happens_once_right_after() -> None:
    assert runs("30 2 * * *", NEW_YORK, "2027-03-13T00:00", 3) == [
        "2027-03-13T07:30",
        "2027-03-14T07:00",  # 03:00 in New York; there is no 02:30
        "2027-03-15T06:30",
    ]


def test_a_daily_run_in_the_repeated_hour_happens_once() -> None:
    expected = ["2027-11-07T05:30", "2027-11-08T06:30"]
    assert runs("30 1 * * *", NEW_YORK, "2027-11-07T00:00", 2) == expected
    # Asked during the second pass, between 01:00 and 01:30 for the second time.
    assert runs("30 1 * * *", NEW_YORK, "2027-11-07T06:15", 1) == expected[1:]


@pytest.mark.parametrize("day", ["2027-03-14", "2027-11-07"])
def test_an_interval_ignores_clock_changes(day: str) -> None:
    found = [
        datetime.fromisoformat(run) for run in runs("*/15 * * * *", NEW_YORK, f"{day}T04:00", 24)
    ]
    assert {later - earlier for earlier, later in pairwise(found)} == {timedelta(minutes=15)}


@pytest.mark.parametrize(
    "cron",
    [
        "",
        "* * * *",
        "* * * * * *",  # with seconds
        "@daily",
        "60 * * * *",
        "* 24 * * *",
        "*/0 * * * *",
        "a * * * *",
        "-1 * * * *",
        "5-1 * * * *",
        "0 0 30 2 *",  # never comes due
        "0 0 */31 2 MON#5",  # nor does this: the first of a month is never its fifth Monday
    ],
)
def test_bad_expressions_are_refused(cron: str) -> None:
    with pytest.raises(InvalidCronError):
        next_run(cron, "UTC", datetime(2027, 1, 1, tzinfo=UTC))
