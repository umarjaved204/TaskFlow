import logging
from uuid import UUID

from sqlalchemy import Engine, exists, func, select
from sqlalchemy.orm import Session

from taskflow.db.models import Application, Job, Queue, Schedule
from taskflow.domain.cron import next_run
from taskflow.domain.states import UNFINISHED, Overlap
from taskflow.engine.submit import insert_job, is_full

logger = logging.getLogger(__name__)


def fire_batch(engine: Engine, max_unfinished: int = 0) -> int:
    """Handle every schedule that is due, and return how many there were.

    max_unfinished is the limit of each application's unfinished jobs, 0 for none.

    Those of disabled applications stay due. Once enabled, each fires once.

    Each has a transaction of its own, so one that cannot fire does not hold up the others.
    """
    with engine.connect() as connection:
        due = connection.scalars(
            select(Schedule.id)
            .join(Application, Application.id == Schedule.application_id)
            .where(Schedule.next_run_at <= func.now(), Application.disabled_at.is_(None))
            .order_by(Schedule.next_run_at)
        ).all()
    fired, failure = 0, None
    for schedule_id in due:
        with engine.connect() as connection:  # if this fails, Postgres is away, so give up
            try:
                with Session(connection) as session, session.begin():
                    fired += _fire(session, schedule_id, max_unfinished)
            except Exception as error:
                error.add_note(f"Schedule {schedule_id}")
                failure = failure or error
    if failure is not None:
        raise failure
    return fired


def _fire(session: Session, schedule_id: UUID, max_unfinished: int) -> bool:
    """Create the job for the run that is due and set the next time, both or neither.

    The run is skipped if an earlier job is unfinished, unless the schedule allows that, and if the
    application has too many unfinished jobs.
    """
    schedule = session.scalar(
        select(Schedule)
        .where(Schedule.id == schedule_id, Schedule.next_run_at <= func.now())
        .with_for_update(skip_locked=True)  # another scheduler has it
    )
    if schedule is None:
        return False
    fields = {"schedule_id": schedule.id, "scheduled_for": schedule.next_run_at}
    unfinished = select(exists().where(Job.schedule_id == schedule.id, Job.status.in_(UNFINISHED)))
    if schedule.overlap is Overlap.SKIP and session.scalar(unfinished):
        logger.info("Skipped a run: an earlier job is unfinished", extra={"fields": fields})
    elif is_full(session, schedule.application_id, max_unfinished):
        message = "Skipped a run: the application has too many unfinished jobs"
        logger.warning(message, extra={"fields": fields})
    else:
        # No run_at: a late run must not get an old ready_at, or it would jump the queue.
        insert_job(
            session,
            session.get_one(Queue, schedule.queue_id),
            task=schedule.task,
            payload=schedule.payload,
            timeout_seconds=schedule.timeout_seconds,
            max_retries=schedule.max_retries,
            priority=schedule.priority,
            schedule_id=schedule.id,
            scheduled_for=schedule.next_run_at,
        )
    # From now, not from the run that was due, so that runs missed meanwhile are not made up.
    now = session.execute(select(func.now())).scalar_one()
    schedule.next_run_at = next_run(schedule.cron, schedule.timezone, now)
    return True
