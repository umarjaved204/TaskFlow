import signal
import sys

from taskflow.broker.ready import POP_SECONDS
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.domain.names import parse_queues
from taskflow.observability.logs import configure_logging
from taskflow.worker.supervisor import Supervisor

if __name__ == "__main__":
    configure_logging()
    settings = Settings()
    modules = [name.strip() for name in settings.task_modules.split(",") if name.strip()]
    if not modules:
        sys.exit("Set TASKFLOW_TASK_MODULES to the modules that contain your handlers.")
    try:
        queues = parse_queues(settings.worker_queues)
    except ValueError as error:
        sys.exit(f"TASKFLOW_WORKER_QUEUES: {error}.")
    supervisor = Supervisor(
        # One connection per slot, and one to read the queues.
        connect_postgres(settings, pool_size=settings.worker_slots + 1, time_limits=True),
        connect_postgres(settings, pool_size=1, time_limits=True),
        connect_redis(settings, socket_timeout=POP_SECONDS + 5),
        modules=modules,
        slots=settings.worker_slots,
        queues=queues,
        shutdown_seconds=settings.shutdown_seconds,
    )
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(stop_signal, lambda *_: supervisor.stop())
    supervisor.run()
