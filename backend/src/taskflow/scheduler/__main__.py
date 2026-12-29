import signal
import sys
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from threading import Thread

from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.fire import fire_batch
from taskflow.engine.loop import Loop
from taskflow.engine.promote import promote_batch
from taskflow.engine.reap import reap_batch
from taskflow.engine.reconcile import reconcile
from taskflow.observability.logs import configure_logging
from taskflow.services.retention import (
    delete_audit_records,
    delete_jobs,
    delete_sessions,
    delete_sign_in_counters,
    delete_workers,
)

SWEEP_SECONDS = 1.0
RECONCILE_SECONDS = 30.0
CLEAN_SECONDS = 3600.0


def once(task: Callable[[], object]) -> int:
    """For a task that handles everything in one call, so that a loop does not repeat it."""
    task()
    return 0


if __name__ == "__main__":
    configure_logging()
    # Exiting halfway through a sweep is safe: the transaction rolls back and the jobs stay as they
    # were.
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(stop_signal, lambda *_: sys.exit(0))
    settings = Settings()
    engine = connect_postgres(settings, pool_size=4, time_limits=True)  # one per loop
    redis = connect_redis(settings)

    # These have threads of their own, because they can take a while: many jobs may be lost at
    # once, and the backlog and the history may be long. Due jobs and dispatch must not wait.
    reaper = Loop({"Reaping lost jobs": partial(reap_batch, engine)}, interval=SWEEP_SECONDS)
    Thread(target=reaper.run, name="reaper", daemon=True).start()
    reconciler = Loop(
        {"Reconciling Redis": partial(once, partial(reconcile, engine, redis))},
        interval=RECONCILE_SECONDS,
    )
    reconciler.wake()  # Redis may have lost its data while no scheduler was running
    Thread(target=reconciler.run, name="reconciler", daemon=True).start()

    if settings.job_retention_days:
        keep = timedelta(days=settings.job_retention_days)
        cleaner = Loop(
            {
                "Deleting old jobs": partial(delete_jobs, engine, keep),
                # After the jobs, whose attempts keep their workers.
                "Deleting old workers": partial(delete_workers, engine),
                "Deleting old sessions": partial(delete_sessions, engine),
                "Deleting old sign-in counters": partial(delete_sign_in_counters, engine),
                "Deleting old audit records": partial(delete_audit_records, engine),
            },
            interval=CLEAN_SECONDS,
        )
        cleaner.wake()  # or a scheduler that restarts every hour would never get to it
        Thread(target=cleaner.run, name="cleaner", daemon=True).start()

    Loop(
        {
            # These two first, so that their jobs are dispatched in the same sweep.
            "Firing schedules": partial(
                fire_batch, engine, settings.max_unfinished_jobs_per_application
            ),
            "Promoting due jobs": partial(promote_batch, engine),
            "Dispatch": partial(dispatch_batch, engine, redis),
        },
        interval=SWEEP_SECONDS,
    ).run()
