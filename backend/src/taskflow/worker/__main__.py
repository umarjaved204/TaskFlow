import sys

from taskflow.broker.ready import POP_SECONDS
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.observability.logs import configure_logging
from taskflow.worker.supervisor import Supervisor

if __name__ == "__main__":
    configure_logging()
    settings = Settings()
    modules = [name.strip() for name in settings.task_modules.split(",") if name.strip()]
    if not modules:
        sys.exit("Set TASKFLOW_TASK_MODULES to the modules that contain your handlers.")
    Supervisor(
        connect_postgres(settings, pool_size=settings.worker_slots + 1),  # 1 to read the queues
        connect_redis(settings, socket_timeout=POP_SECONDS + 5),
        modules=modules,
        slots=settings.worker_slots,
    ).run()
