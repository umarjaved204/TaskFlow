import time

import pytest
from redis import RedisError

from taskflow.broker.outage import PAUSE_SECONDS, RedisOutage


def test_an_outage_lasts_until_a_success_and_each_failure_starts_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    outage = RedisOutage()
    assert (outage.active, outage.pause()) == (False, 0)
    for _ in range(2):
        with pytest.raises(RedisError), outage.watch():
            raise RedisError
        assert (outage.active, outage.pause()) == (True, PAUSE_SECONDS)
        now += PAUSE_SECONDS
        assert (outage.active, outage.pause()) == (True, 0)
    with outage.watch():
        pass
    assert (outage.active, outage.pause()) == (False, 0)
