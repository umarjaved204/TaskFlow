from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taskflow.db.models import Application, Job, Queue
from taskflow.domain.states import FINISHED, TRANSITIONS, JobStatus
from taskflow.engine.transitions import transition


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session  # never committed


def new_queue(session: Session) -> Queue:
    """Create a queue in an application of its own."""
    application = Application(name=f"app-{uuid4()}")
    session.add(application)
    session.flush()
    queue = Queue(
        application_id=application.id,
        name="q",
        default_timeout_seconds=60,
        max_retries=5,
        retry_initial_delay_seconds=5,
        retry_multiplier=2,
        retry_max_delay_seconds=900,
    )
    session.add(queue)
    session.flush()
    return queue


def new_job(session: Session, queue: Queue, status: JobStatus = JobStatus.PENDING) -> UUID:
    job = Job(
        application_id=queue.application_id,
        queue_id=queue.id,
        task="t",
        payload={"n": 1},
        status=status,
        finished_at=func.now() if status in FINISHED else None,
        timeout_seconds=60,
        max_retries=0,
    )
    session.add(job)
    session.flush()
    return job.id


def test_postgres_applies_exactly_the_allowed_transitions(session: Session) -> None:
    queue = new_queue(session)
    moved = set()
    for old in JobStatus:
        for new in JobStatus:
            job_id, bystander = new_job(session, queue, old), new_job(session, queue, old)
            changed = session.scalars(
                transition(new).where(Job.id == job_id).returning(Job.id)
            ).all()
            session.expire_all()
            if changed:
                moved.add((old, new))
            assert session.scalar(select(Job.status).where(Job.id == job_id)) == (
                new if changed else old
            )
            assert session.scalar(select(Job.status).where(Job.id == bystander)) == old
    assert moved == {(old, new) for old, targets in TRANSITIONS.items() for new in targets}


def test_postgres_refuses_an_unknown_status(session: Session) -> None:
    job_id = new_job(session, new_queue(session))
    with pytest.raises(IntegrityError, match="ck_jobs_status"):
        session.execute(text("UPDATE jobs SET status = 'paused' WHERE id = :id"), {"id": job_id})


@pytest.mark.parametrize("status", JobStatus)
def test_a_job_has_a_finish_time_exactly_when_it_is_finished(
    session: Session, status: JobStatus
) -> None:
    job_id = new_job(session, new_queue(session), status)
    wrong = "NULL" if status in FINISHED else "now()"
    with pytest.raises(IntegrityError, match="ck_jobs_finished_at"):
        session.execute(
            text(f"UPDATE jobs SET finished_at = {wrong} WHERE id = :id"),  # noqa: S608
            {"id": job_id},
        )


def test_a_job_cannot_use_another_applications_queue(session: Session) -> None:
    mine, theirs = new_queue(session), new_queue(session)
    job_id = new_job(session, mine)  # its own queue is fine

    with (
        pytest.raises(IntegrityError, match="fk_jobs_queue_id_application_id"),
        session.begin_nested(),
    ):
        session.add(
            Job(
                application_id=mine.application_id,
                queue_id=theirs.id,
                task="t",
                payload={},
                status=JobStatus.PENDING,
                timeout_seconds=60,
                max_retries=0,
            )
        )
        session.flush()

    with pytest.raises(IntegrityError, match="fk_jobs_queue_id_application_id"):
        session.execute(
            text("UPDATE jobs SET queue_id = :queue WHERE id = :id"),
            {"queue": theirs.id, "id": job_id},
        )


def test_new_jobs_are_ready_when_they_are_created(session: Session) -> None:
    job = session.get_one(Job, new_job(session, new_queue(session)))
    assert job.status is JobStatus.PENDING
    assert job.ready_at == job.created_at
    assert job.payload == {"n": 1}
