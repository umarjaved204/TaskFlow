import logging
import random
import time
from bisect import bisect_right
from collections.abc import Callable, Iterable
from uuid import UUID

from redis import Redis
from sqlalchemy import Engine
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from taskflow.broker import ready
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import Claim, ClaimRefusedError, claim
from taskflow.engine.dispatch import dispatch_queue
from taskflow.engine.finish import RELEASED, Outcome, finish
from taskflow.observability.logs import log_context
from taskflow.worker.child import Child
from taskflow.worker.lease import Heartbeat, Lease

logger = logging.getLogger(__name__)

_MESSAGES = {JobStatus.PENDING: "Job released", JobStatus.CANCELLED: "Job cancelled"}

PAUSE_SECONDS = 1.0
RETRY_SECONDS = 1.0
SKIP_SECONDS = 1.0  # give or take a quarter


class Slot:
    """Runs one job at a time."""

    def __init__(
        self,
        engine: Engine,
        redis: Redis,
        worker_id: UUID,
        child: Child,
        heartbeat: Heartbeat,
        is_stopping: Callable[[], bool] = lambda: False,
        must_release: Callable[[], bool] = lambda: False,
        skip_until: dict[UUID, float] | None = None,
    ) -> None:
        """skip_until holds the queues to leave alone for now. The slots of a worker share it."""
        self._engine = engine
        self._redis = redis
        self._worker_id = worker_id
        self._child = child
        self._heartbeat = heartbeat
        self._is_stopping = is_stopping
        self._must_release = must_release
        self._skip_until = {} if skip_until is None else skip_until
        self._last_queue: UUID | None = None

    def run_next(self, queue_ids: Iterable[UUID]) -> tuple[Claim, Outcome | None] | None:
        """Wait briefly for a job, run it and record how it ended. None if there was no job.

        The outcome is None if the lease ended before the handler did.
        """
        # Before asking for work, so that slow imports never use up a lease.
        if not self._child.wait_until_ready():
            return None
        lease = self.next_job(queue_ids)
        if lease is None:
            return None
        job = lease.claim
        with self._heartbeat.renewing(lease), log_context(job_id=job.job_id, attempt=job.attempt):
            logger.info("Job started", extra={"fields": {"task": job.task}})
            status = None
            outcome = self._child.run(
                job,
                lambda: lease.is_over() or lease.cancel_requested or self._must_release(),
            )
            if outcome is None and not lease.is_over():
                outcome = RELEASED  # which cancels the job if that was requested
            if outcome is None:
                logger.warning("The lease was lost or ran out; the handler was stopped")
            elif status := self._finish(lease, outcome):
                fields = {"status": status, "error_type": outcome.error_type}
                logger.info(_MESSAGES.get(status, "Job finished"), extra={"fields": fields})
            else:
                logger.warning("The outcome was not recorded; this attempt may have lost the job")
        if status is not None and job.limited and self._last_queue is not None:
            # Fill the place it leaves now, not at the next sweep. If this fails, the sweep does it.
            dispatch_queue(self._engine, self._redis, self._last_queue)
        return job, outcome

    def _finish(self, lease: Lease, outcome: Outcome) -> JobStatus | None:
        """Record the outcome. If Postgres is unreachable, keep trying until the lease is over."""
        while True:
            try:
                return finish(self._engine, lease.claim, outcome)
            except (OperationalError, InterfaceError, PoolTimeoutError) as error:
                logger.warning("Could not record the outcome: %s", type(error).__name__)
                if lease.is_over():
                    return None
                time.sleep(RETRY_SECONDS)

    def next_job(self, queue_ids: Iterable[UUID]) -> Lease | None:
        """Wait briefly for a job from any of these queues (at least one) and claim it."""
        now = time.monotonic()
        waits = {queue_id: self._skip_until.get(queue_id, now) - now for queue_id in queue_ids}
        allowed = [queue_id for queue_id, wait in waits.items() if wait <= 0]
        if not allowed:  # Redis refuses a pop without keys
            time.sleep(min(waits.values()))
            return None
        popped = ready.pop(self._redis, self._rotate(allowed))
        if popped is None:
            return None
        self._last_queue = popped.queue_id
        if self._is_stopping():
            ready.put_back(self._redis, popped)
            return None
        sent_at = time.monotonic()
        try:
            job = claim(self._engine, self._worker_id, popped.job_id)
            return None if job is None else Lease(job, sent_at)
        except ClaimRefusedError:
            # Without this, every slot would go through the queue's other IDs as fast as it can.
            skip_for = SKIP_SECONDS * random.uniform(0.75, 1.25)  # noqa: S311
            self._skip_until[popped.queue_id] = time.monotonic() + skip_for
            return None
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
