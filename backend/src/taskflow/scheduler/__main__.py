import signal
import sys

from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.engine.dispatch import Dispatcher
from taskflow.observability.logs import configure_logging

SWEEP_SECONDS = 1.0

if __name__ == "__main__":
    configure_logging()
    # Exiting halfway through a sweep is safe: the transaction rolls back and the jobs stay pending.
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(stop_signal, lambda *_: sys.exit(0))
    settings = Settings()
    Dispatcher(
        connect_postgres(settings, pool_size=1), connect_redis(settings), interval=SWEEP_SECONDS
    ).run()
