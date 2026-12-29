import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager

from redis import RedisError

logger = logging.getLogger(__name__)

PAUSE_SECONDS = 5.0


class RedisOutage:
    """Shared by the API's threads, so that requests stop using Redis once it has failed.

    Only the dispatcher tries again, after a pause. A try can take seconds, for example if the name
    of a stopped container has to be looked up, and no request should wait for that.
    """

    def __init__(self) -> None:
        self.active = False
        self._paused_until = 0.0

    def pause(self) -> float:
        """Return how many seconds the dispatcher should still leave Redis alone."""
        return max(0.0, self._paused_until - time.monotonic()) if self.active else 0.0

    @contextmanager
    def watch(self) -> Iterator[None]:
        """Put every use of Redis in this block. A RedisError starts an outage, success ends it."""
        try:
            yield
        except RedisError:
            self._paused_until = time.monotonic() + PAUSE_SECONDS
            if not self.active:
                self.active = True
                logger.warning("Redis failed; requests do not use it until it is back")
            raise
        if self.active:
            self.active = False
            logger.info("Redis is back")
