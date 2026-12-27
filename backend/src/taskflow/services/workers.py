from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import Row, and_, case, func, literal, select
from sqlalchemy.orm import Session

from taskflow.db.models import Job, JobAttempt, Worker
from taskflow.domain.states import JobStatus, WorkerState

DEAD_AFTER = timedelta(seconds=30)  # three signs of life missed


def list_workers(session: Session) -> Sequence[Row[*tuple[Any, ...]]]:
    """Newest first, with each worker's state and busy slots, by the database clock."""
    # shortcut: returns every worker ever started, page it when the admin API lists them
    busy = (
        select(JobAttempt.worker_id, func.count().label("busy"))
        # A job that the worker has lost has a newer attempt, another status or an expired lease.
        .join(Job, and_(Job.id == JobAttempt.job_id, Job.attempt == JobAttempt.attempt))
        .where(Job.status == JobStatus.RUNNING, Job.lease_expires_at > func.now())
        .group_by(JobAttempt.worker_id)
        .subquery()
    )
    state = case(
        (Worker.stopped_at.is_not(None), literal(WorkerState.STOPPED.value)),
        (Worker.last_seen_at < func.now() - DEAD_AFTER, literal(WorkerState.DEAD.value)),
        (Worker.stopping_at.is_not(None), literal(WorkerState.DRAINING.value)),
        else_=literal(WorkerState.ACTIVE.value),
    )
    return session.execute(
        select(
            Worker.id,
            Worker.host,
            Worker.slots,
            func.coalesce(busy.c.busy, 0).label("busy"),
            state.label("state"),
            Worker.started_at,
            Worker.last_seen_at,
        )
        .outerjoin(busy, busy.c.worker_id == Worker.id)
        .order_by(Worker.id.desc())
    ).all()
