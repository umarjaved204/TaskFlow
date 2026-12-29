import logging
import math
import socket
import time
from collections.abc import Sequence
from threading import Thread
from typing import Any
from uuid import UUID

from redis import Redis, RedisError
from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from taskflow.db.models import Application, Queue, Worker
from taskflow.observability.logs import log_context
from taskflow.worker.child import Child
from taskflow.worker.lease import Heartbeat
from taskflow.worker.slot import PAUSE_SECONDS, Slot

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 5.0
CHECK_SECONDS = 0.5


class Supervisor:
    """A worker process: several slots, each in its own thread, for all queues but those that are
    paused or belong to a disabled application."""

    def __init__(
        self,
        engine: Engine,
        heartbeat_engine: Engine,
        redis: Redis,
        *,
        modules: Sequence[str],
        slots: int,
        shutdown_seconds: float,
    ) -> None:
        self._engine = engine
        self._heartbeat_engine = heartbeat_engine
        self._heartbeat = Heartbeat(heartbeat_engine)
        self._redis = redis
        self._modules = modules
        self._slots = slots
        self._queue_ids: Sequence[UUID] = ()
        self._skip_until: dict[UUID, float] = {}
        self._shutdown_seconds = shutdown_seconds
        self._release_at = math.inf
        self._stopping = False

    def stop(self) -> None:
        """Take no more jobs, and let run() return once the running ones have finished.

        Those that take longer than shutdown_seconds go back to the queue.
        Safe to call from a signal handler, because it takes no lock.
        """
        if not self._stopping:  # a second signal does not start the time again
            self._release_at = time.monotonic() + self._shutdown_seconds
        self._stopping = True

    def run(self) -> None:
        with self._engine.begin() as connection:
            worker_id = connection.execute(
                insert(Worker).values(self._describe()).returning(Worker.id)
            ).scalar_one()
        with log_context(worker_id=worker_id):
            logger.info("Worker started", extra={"fields": {"slots": self._slots}})
            heartbeat = Thread(target=self._run_heartbeat, args=(worker_id,), daemon=True)
            heartbeat.start()
            slots = [
                Thread(target=self._run_slot, args=(worker_id,), name=f"slot-{number}", daemon=True)
                for number in range(self._slots)
            ]
            for slot in slots:
                slot.start()
            refresh_at = 0.0
            while not self._stopping:
                if time.monotonic() >= refresh_at:
                    self._refresh_queues()
                    refresh_at = time.monotonic() + REFRESH_SECONDS
                time.sleep(CHECK_SECONDS)
            logger.info("Worker stopping; running jobs may finish")
            self._report(self._engine, worker_id)  # now, not at the next heartbeat
            for slot in slots:
                slot.join()
            self._heartbeat.stop()  # only now: until then, running jobs need their leases
            heartbeat.join(10)  # it may be in the middle of a renewal
            self._report(self._engine, worker_id, stopped=True)
            logger.info("Worker stopped")

    def _refresh_queues(self) -> None:
        try:
            with self._engine.connect() as connection:
                self._queue_ids = connection.scalars(
                    select(Queue.id)
                    .join(Application)
                    .where(Queue.paused_at.is_(None), Application.disabled_at.is_(None))
                ).all()
        except SQLAlchemyError:
            logger.warning("Could not read the queues; using the last list", exc_info=True)

    def _run_heartbeat(self, worker_id: UUID) -> None:
        with log_context(worker_id=worker_id):
            self._heartbeat.run(lambda: self._report(self._heartbeat_engine, worker_id))

    def _report(self, engine: Engine, worker_id: UUID, *, stopped: bool = False) -> None:
        """Say that this worker is alive, and whether it is stopping or has stopped.

        Adds the worker again if it was silent for so long that it has been deleted.
        """
        news: dict[str, Any] = {"last_seen_at": func.now()}
        if self._stopping:
            news["stopping_at"] = func.now()
        if stopped:
            news["stopped_at"] = func.now()
        report = insert(Worker).values(id=worker_id, **self._describe(), **news)
        if self._stopping:  # the first time counts
            news["stopping_at"] = func.coalesce(Worker.stopping_at, func.now())
        try:
            with engine.begin() as connection:
                connection.execute(report.on_conflict_do_update(index_elements=["id"], set_=news))
        except SQLAlchemyError as error:
            logger.warning("Could not report the worker's status: %s", type(error).__name__)

    def _describe(self) -> dict[str, Any]:
        return {"host": socket.gethostname()[:255], "slots": self._slots}

    def _run_slot(self, worker_id: UUID) -> None:
        child = Child(self._modules, worker_id)
        slot = Slot(
            self._engine,
            self._redis,
            worker_id,
            child,
            self._heartbeat,
            is_stopping=lambda: self._stopping,
            must_release=lambda: time.monotonic() >= self._release_at,
            skip_until=self._skip_until,
        )
        with log_context(worker_id=worker_id):  # a new thread starts without it
            while not self._stopping:
                queue_ids = self._queue_ids
                if not queue_ids:  # Redis refuses a pop without keys
                    time.sleep(PAUSE_SECONDS)
                    continue
                try:
                    slot.run_next(queue_ids)
                except RedisError as error:
                    logger.warning("Redis is not reachable: %s", type(error).__name__)
                    time.sleep(PAUSE_SECONDS)
                except Exception:  # a slot that stops would go unnoticed
                    logger.exception("The slot hit an error and carries on")
                    time.sleep(PAUSE_SECONDS)
        child.kill()
