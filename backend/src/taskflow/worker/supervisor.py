import logging
import socket
import time
from collections.abc import Sequence
from threading import Thread
from uuid import UUID

from redis import Redis
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import SQLAlchemyError

from taskflow.db.models import Queue, Worker
from taskflow.observability.logs import log_context
from taskflow.worker.child import Child
from taskflow.worker.slot import PAUSE_SECONDS, Slot

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 5.0


class Supervisor:
    """A worker process: several slots, each in its own thread, that serve every queue."""

    def __init__(self, engine: Engine, redis: Redis, *, modules: Sequence[str], slots: int) -> None:
        self._engine = engine
        self._redis = redis
        self._modules = modules
        self._slots = slots
        self._queue_ids: Sequence[UUID] = ()

    def run(self) -> None:
        with self._engine.begin() as connection:
            worker_id = connection.execute(
                insert(Worker).values(host=socket.gethostname()[:255]).returning(Worker.id)
            ).scalar_one()
        with log_context(worker_id=worker_id):
            logger.info("Worker started", extra={"fields": {"slots": self._slots}})
            for number in range(self._slots):
                Thread(
                    target=self._run_slot, args=(worker_id,), name=f"slot-{number}", daemon=True
                ).start()
            while True:
                self._refresh_queues()
                time.sleep(REFRESH_SECONDS)

    def _refresh_queues(self) -> None:
        try:
            with self._engine.connect() as connection:
                self._queue_ids = connection.scalars(select(Queue.id)).all()
        except SQLAlchemyError:
            logger.warning("Could not read the queues; using the last list", exc_info=True)

    def _run_slot(self, worker_id: UUID) -> None:
        slot = Slot(self._engine, self._redis, worker_id, Child(self._modules, worker_id))
        with log_context(worker_id=worker_id):  # a new thread starts without it
            while True:
                queue_ids = self._queue_ids
                if not queue_ids:  # Redis refuses a pop without keys
                    time.sleep(PAUSE_SECONDS)
                    continue
                try:
                    slot.run_next(queue_ids)
                except Exception:  # a slot that stops would go unnoticed
                    logger.exception("The slot hit an error and carries on")
                    time.sleep(PAUSE_SECONDS)
