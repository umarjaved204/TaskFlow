from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from cronsim import CronSim, CronSimError


class InvalidCronError(ValueError):
    pass


def next_run(cron: str, timezone: str, after: datetime) -> datetime:
    """The first time after this moment that matches the cron expression, in UTC.

    When the clocks go forward, a run at a fixed time that is skipped happens right after the gap.
    When they go back, it happens only the first time. Raises InvalidCronError.
    """
    if len(cron.split()) != 5:  # cronsim also accepts a sixth, for seconds
        raise InvalidCronError("Must have five fields: minute, hour, day, month and weekday")
    try:
        runs = CronSim(cron, after.astimezone(ZoneInfo(timezone)))
    except CronSimError as error:
        raise InvalidCronError(str(error)) from None
    for run in runs:
        # In UTC, because Python compares times of one zone by their wall clock. In the repeated
        # hour, cronsim can answer with the first pass although the second has begun.
        moment = run.astimezone(UTC)
        if moment > after:
            return moment
    raise InvalidCronError("Never comes due")
