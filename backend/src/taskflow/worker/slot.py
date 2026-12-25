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
from taskflow.engine.finish import Outcome, finish
from taskflow.observability.logs import log_context
from taskflow.worker.child import Child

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
        """Wait briefly for a job, run it and record how it ended. None if there was no job."""
        # Before asking for work, so that slow imports never use up a lease.
        if not self._child.wait_until_ready():
            return None
        job = self.next_job(queue_ids)
        if job is None:
            return None
        with log_context(job_id=job.job_id, attempt=job.attempt):
            logger.info("Job started", extra={"fields": {"task": job.task}})
            outcome = self._child.run(job)
            if finish(self._engine, job, outcome):
                status = "completed" if outcome.error_type is None else "failed"
                fields = {"status": status, "error_type": outcome.error_type}
                logger.info("Job finished", extra={"fields": fields})
            else:
                logger.warning("The job is no longer this attempt's; its outcome was dropped")
        return job, outcome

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
