from collections.abc import Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Row, and_, case, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.orm import Session

from taskflow.db.models import Job, JobAttempt, Worker
from taskflow.domain.states import JobStatus, WorkerState
from taskflow.services.paging import newest_first

DEAD_AFTER = timedelta(seconds=30)  # three signs of life missed
LISTED_FOR = timedelta(hours=24)  # after the last sign of life


def list_workers(
    session: Session, *, before: UUID | None = None, limit: int | None = None
) -> Sequence[Row[*tuple[Any, ...]]]:
    """Newest first, with each worker's state and running jobs, by the database clock."""
    busy = (
        select(
            JobAttempt.worker_id,
            func.count().label("busy"),
            func.jsonb_agg(
                aggregate_order_by(
                    func.jsonb_build_object(
                        "id", Job.id, "application_id", Job.application_id, "task", Job.task
                    ),
                    JobAttempt.started_at,
                    Job.id,
                )
            ).label("jobs"),
        )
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
    query = (
        select(
            Worker.id,
            Worker.host,
            Worker.slots,
            Worker.queues,
            func.coalesce(busy.c.busy, 0).label("busy"),
            func.coalesce(busy.c.jobs, literal([], JSONB)).label("jobs"),
            state.label("state"),
            Worker.started_at,
            Worker.last_seen_at,
        )
        .outerjoin(busy, busy.c.worker_id == Worker.id)
        .where(Worker.last_seen_at > func.now() - LISTED_FOR)
    )
    return session.execute(newest_first(query, Worker.id, before, limit)).all()
