import logging
from threading import Event

from redis import Redis
from sqlalchemy import Engine, select

from taskflow.broker import ready
from taskflow.db.models import Job
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import transition

logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def dispatch_batch(engine: Engine, redis: Redis) -> int:
    """Push the oldest pending jobs to Redis, mark them queued, and return how many there were."""
    redis.ping()  # fail here, before locking any rows
    with engine.begin() as connection:
        jobs = connection.execute(
            select(Job.id, Job.queue_id, Job.ready_at)
            .where(Job.status == JobStatus.PENDING)
            .order_by(Job.ready_at)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)  # another dispatcher has those
        ).all()
        if jobs:
            # Push first. A crash after this leaves the jobs pending, and they are pushed again.
            # Marking them first could leave jobs queued that Redis has never seen.
            ready.push(redis, [(job.id, job.queue_id, job.ready_at) for job in jobs])
            connection.execute(
                transition(JobStatus.QUEUED).where(Job.id.in_([job.id for job in jobs]))
            )
    return len(jobs)


class Dispatcher:
    """Dispatches pending jobs whenever it is woken and, if given an interval, that often too."""

    def __init__(self, engine: Engine, redis: Redis, *, interval: float | None = None) -> None:
        self._engine = engine
        self._redis = redis
        self._interval = interval
        self._wake = Event()
        self._stopping = False
        self._failure: type[Exception] | None = None

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()

    def run(self) -> None:
        while True:
            self._wake.wait(self._interval)
            self._wake.clear()  # before dispatching, so a wake-up during it is not lost
            if self._stopping:
                return
            self._dispatch_all()

    def _dispatch_all(self) -> None:
        try:
            while not self._stopping and dispatch_batch(self._engine, self._redis):
                pass
        except Exception as error:  # whatever it is, the jobs stay pending and the loop must live
            if type(error) is not self._failure:  # once per outage, not once per sweep
                logger.warning("Dispatch failed; jobs stay pending", exc_info=True)
            self._failure = type(error)
        else:
            if self._failure is not None:
                logger.info("Dispatch works again")
            self._failure = None
