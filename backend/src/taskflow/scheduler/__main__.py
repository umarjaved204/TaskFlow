import signal
import sys
from functools import partial

from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.loop import Loop
from taskflow.engine.promote import promote_batch
from taskflow.engine.reap import reap_batch
from taskflow.observability.logs import configure_logging

SWEEP_SECONDS = 1.0

if __name__ == "__main__":
    configure_logging()
    # Exiting halfway through a sweep is safe: the transaction rolls back and the jobs stay as they
    # were.
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(stop_signal, lambda *_: sys.exit(0))
    settings = Settings()
    engine = connect_postgres(settings, pool_size=1, time_limits=True)
    Loop(
        {
            # First, so that a due retry is dispatched in the same sweep.
            "Promoting retries": partial(promote_batch, engine),
            "Reaping lost jobs": partial(reap_batch, engine),
            "Dispatch": partial(dispatch_batch, engine, connect_redis(settings)),
        },
        interval=SWEEP_SECONDS,
    ).run()
