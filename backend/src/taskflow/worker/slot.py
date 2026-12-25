import logging
import time
from bisect import bisect_right
from collections.abc import Iterable
from uuid import UUID

from redis import Redis
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from taskflow.broker import ready
from taskflow.engine.claim import Claim, claim
from taskflow.worker.child import Child, Outcome

logger = logging.getLogger(__name__)

PAUSE_SECONDS = 1.0


class Slot:
    """Runs one job at a time."""

    def __init__(self, engine: Engine, redis: Redis, worker_id: UUID, child: Child) -> None:
        self._engine = engine
        self._redis = redis
        self._worker_id = worker_id
        self._child = child
        self._last_queue: UUID | None = None

    def run_next(self, queue_ids: Iterable[UUID]) -> tuple[Claim, Outcome] | None:
        """Wait briefly for a job and run it. Returns None if there was nothing to run."""
        # Before asking for work, so that slow imports never use up a lease.
        if not self._child.wait_until_ready():
            return None
        job = self.next_job(queue_ids)
        return None if job is None else (job, self._child.run(job))

    def next_job(self, queue_ids: Iterable[UUID]) -> Claim | None:
        """Wait briefly for a job from any of these queues (at least one) and claim it."""
        popped = ready.pop(self._redis, self._rotate(queue_ids))
        if popped is None:
            return None
        self._last_queue = popped.queue_id
        try:
            return claim(self._engine, self._worker_id, popped.job_id)
        except SQLAlchemyError:
            logger.warning(
                "Claim failed; the job goes back to Redis",
                exc_info=True,
                extra={"fields": {"job_id": popped.job_id}},
            )
            ready.put_back(self._redis, popped)
            time.sleep(PAUSE_SECONDS)
            return None

    def _rotate(self, queue_ids: Iterable[UUID]) -> list[UUID]:
        """Start just after the queue served last: Redis always serves the first non-empty one."""
        ordered = sorted(queue_ids)
        if self._last_queue is None:
            return ordered
        start = bisect_right(ordered, self._last_queue)
        return ordered[start:] + ordered[:start]
