import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Lock

from sqlalchemy import Engine

from taskflow.engine.claim import LEASE, Claim, renew

logger = logging.getLogger(__name__)

RENEW_SECONDS = 10.0
RETRY_SECONDS = 1.0
# Shorter than the lease by the time it may take to notice and to kill the child.
HOLD_SECONDS = LEASE.total_seconds() - 5


class Lease:
    """This worker's hold on one attempt. A slot's next job gets a new one, so news that arrives
    late, about an attempt that is over, cannot touch the job running now.
    """

    def __init__(self, claim: Claim, sent_at: float) -> None:
        self.claim = claim
        self.lost = False
        self.cancel_requested = False
        self.extend(sent_at)

    def extend(self, sent_at: float) -> None:
        """Count from when the claim or renewal was sent, by the monotonic clock.

        Postgres starts the real lease after that, so a slow reply cannot make this one longer.
        """
        self._deadline = sent_at + HOLD_SECONDS

    def is_over(self) -> bool:
        return self.lost or time.monotonic() >= self._deadline


class Heartbeat:
    """Renews the leases of all slots. Give it an engine of its own, so it never has to wait for
    a connection that a slot is using.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._leases: set[Lease] = set()
        self._lock = Lock()
        self._stop = Event()

    @contextmanager
    def renewing(self, lease: Lease) -> Iterator[None]:
        """Keep renewing the lease until the block ends."""
        with self._lock:
            self._leases.add(lease)
        try:
            yield
        finally:
            with self._lock:
                self._leases.remove(lease)

    def run(self, report: Callable[[], None] = lambda: None) -> None:
        """Renew every RENEW_SECONDS, and call report after each renewal, even one of no leases."""
        wait = RENEW_SECONDS
        while not self._stop.wait(wait):
            try:
                self.renew_all()
                wait = RENEW_SECONDS
                report()  # last, so that it cannot hold up a renewal that is due
            except Exception as error:  # without this thread, every job would be stopped
                logger.warning("Could not renew the leases: %s", type(error).__name__)
                wait = RETRY_SECONDS

    def stop(self) -> None:
        self._stop.set()

    def renew_all(self) -> None:
        with self._lock:
            leases = list(self._leases)
        if not leases:
            return
        sent_at = time.monotonic()
        renewed = renew(self._engine, [lease.claim for lease in leases])
        for lease in leases:
            cancel_requested = renewed.get((lease.claim.job_id, lease.claim.attempt))
            if cancel_requested is None:
                lease.lost = True
            else:
                lease.extend(sent_at)
                lease.cancel_requested = cancel_requested
