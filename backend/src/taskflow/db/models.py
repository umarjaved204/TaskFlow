from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from taskflow.domain.states import AttemptOutcome, FailureReason, JobStatus, Overlap

ERROR_TYPE_LENGTH = 200
ERROR_MESSAGE_LENGTH = 2000


def _one_of(values: type[StrEnum], name: str) -> Enum:
    """Text that Postgres only accepts if it is one of these values."""
    return Enum(
        values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda members: [member.value for member in members],
    )


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    name: Mapped[str] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    application_id: Mapped[UUID] = mapped_column(ForeignKey("applications.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(12), unique=True)
    secret_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Queue(Base):
    __tablename__ = "queues"
    __table_args__ = (
        UniqueConstraint("application_id", "name"),
        UniqueConstraint("id", "application_id"),  # target of the foreign key in Job
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    application_id: Mapped[UUID] = mapped_column(ForeignKey("applications.id"))
    name: Mapped[str] = mapped_column(String(63))
    default_timeout_seconds: Mapped[int]
    max_retries: Mapped[int]  # for jobs that do not set their own
    retry_initial_delay_seconds: Mapped[int]
    retry_multiplier: Mapped[float]
    retry_max_delay_seconds: Mapped[int]
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    concurrency_limit: Mapped[int | None]  # null means no limit
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        # Both columns together, so a job cannot use another application's queue.
        ForeignKeyConstraint(
            ["queue_id", "application_id"], ["queues.id", "queues.application_id"]
        ),
        CheckConstraint(
            "(finished_at IS NOT NULL) = (status IN ('completed', 'failed', 'cancelled'))",
            name="finished_at",
        ),
        # For listing newest first, by application or by queue.
        Index(None, "application_id", "id"),
        Index(None, "queue_id", "id"),
        # For the dispatcher, which takes the best pending jobs of each queue every second.
        Index("ix_jobs_pending", "queue_id", "score", postgresql_where=text("status = 'pending'")),
        # For the scheduler, which looks for due jobs every second.
        Index(
            "ix_jobs_waiting",
            "ready_at",
            postgresql_where=text("status IN ('scheduled', 'retrying')"),
        ),
        # For the scheduler, which looks for expired leases every second.
        Index("ix_jobs_running", "lease_expires_at", postgresql_where=text("status = 'running'")),
        # For the scheduler, which goes through all queued jobs to repair Redis.
        Index("ix_jobs_queued", "id", postgresql_where=text("status = 'queued'")),
        # For counting what takes up a queue's concurrency limit, however long other queues are.
        Index(
            "ix_jobs_active", "queue_id", postgresql_where=text("status IN ('queued', 'running')")
        ),
        # For listing failed jobs, which are few among many completed ones.
        Index("ix_jobs_failed", "application_id", "id", postgresql_where=text("status = 'failed'")),
        # For counting unfinished jobs by state, and those of one application. They are few among
        # many finished ones.
        Index(
            "ix_jobs_unfinished",
            "status",
            "application_id",
            postgresql_where=text(
                "status IN ('scheduled', 'pending', 'queued', 'running', 'retrying')"
            ),
        ),
        # For deleting the jobs that finished longest ago.
        Index(
            "ix_jobs_finished_at", "finished_at", postgresql_where=text("finished_at IS NOT NULL")
        ),
        # Makes sure that a key creates one job per application, however many requests race.
        Index(
            "ix_jobs_idempotency_key",
            "application_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        # Makes sure that a schedule creates one job per run time, however many schedulers race.
        Index(
            "ix_jobs_schedule_run",
            "schedule_id",
            "scheduled_for",
            unique=True,
            postgresql_where=text("schedule_id IS NOT NULL"),
        ),
        # For the overlap rule of schedules, however many finished jobs they have.
        Index(
            "ix_jobs_schedule_unfinished",
            "schedule_id",
            postgresql_where=text(
                "schedule_id IS NOT NULL"
                " AND status IN ('scheduled', 'pending', 'queued', 'running', 'retrying')"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    application_id: Mapped[UUID]
    queue_id: Mapped[UUID]
    task: Mapped[str] = mapped_column(String(200))
    payload: Mapped[Any] = mapped_column(JSONB)
    # Change it only through taskflow.engine.transitions.
    status: Mapped[JobStatus] = mapped_column(_one_of(JobStatus, "status"))
    timeout_seconds: Mapped[int]
    # Goes up on every claim and never resets, so it tells a worker's own claim from a later one.
    attempt: Mapped[int] = mapped_column(server_default=text("0"))
    max_retries: Mapped[int]
    # Failures since the job was submitted. Unlike attempt, it only counts what uses up a retry.
    failure_count: Mapped[int] = mapped_column(server_default=text("0"))
    failure_reason: Mapped[FailureReason | None] = mapped_column(
        _one_of(FailureReason, "failure_reason")
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[Any | None] = mapped_column(JSONB)
    # A running job goes on until its worker sees this. It may still complete first.
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set exactly while the job is in a finished state.
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Both empty if the job was submitted without a key.
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    request_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    # Both empty if a client submitted the job. Deleting the schedule empties only the first.
    schedule_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("schedules.id", ondelete="SET NULL")
    )
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the next or current attempt could start: at submission, at its run time, or when its
    # retry was due.
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    priority: Mapped[int] = mapped_column(server_default=text("0"))
    # The job's place in its queue: the lowest runs first. Each priority level is worth a head start
    # of 60 s. Postgres only accepts an expression that does not depend on the session's time zone.
    score: Mapped[float] = mapped_column(
        Double,
        Computed(
            "(EXTRACT(epoch FROM (ready_at AT TIME ZONE 'UTC'))"
            " - (priority * 60)::numeric)::double precision",
            persisted=True,
        ),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Schedule(Base):
    __tablename__ = "schedules"
    __table_args__ = (
        UniqueConstraint("application_id", "name"),
        # Both columns together, so a schedule cannot use another application's queue.
        ForeignKeyConstraint(
            ["queue_id", "application_id"], ["queues.id", "queues.application_id"]
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    application_id: Mapped[UUID]
    queue_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(63))
    cron: Mapped[str] = mapped_column(String(100))
    timezone: Mapped[str] = mapped_column(String(64))
    task: Mapped[str] = mapped_column(String(200))
    payload: Mapped[Any] = mapped_column(JSONB)
    # Null for the queue's own setting at the time of each run.
    timeout_seconds: Mapped[int | None]
    max_retries: Mapped[int | None]
    priority: Mapped[int]
    overlap: Mapped[Overlap] = mapped_column(_one_of(Overlap, "overlap"))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # no next run then
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    host: Mapped[str] = mapped_column(String(255))
    slots: Mapped[int]
    # As in TASKFLOW_WORKER_QUEUES. Empty if it serves every queue.
    queues: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    stopping_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobAttempt(Base):
    __tablename__ = "job_attempts"

    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    attempt: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    # Indexed for deleting workers, which must not have attempts.
    worker_id: Mapped[UUID] = mapped_column(ForeignKey("workers.id"), index=True)
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the job's, when claimed
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Indexed for the statistics, which cover a period of time.
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    outcome: Mapped[AttemptOutcome | None] = mapped_column(_one_of(AttemptOutcome, "outcome"))
    retry_delay_seconds: Mapped[float | None]  # empty if no retry followed
    # Both empty if the attempt succeeded.
    error_type: Mapped[str | None] = mapped_column(String(ERROR_TYPE_LENGTH))
    error_message: Mapped[str | None] = mapped_column(String(ERROR_MESSAGE_LENGTH))


class AuditRecord(Base):
    __tablename__ = "audit_log"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    target: Mapped[str] = mapped_column(String(200))
    application_id: Mapped[UUID | None] = mapped_column(ForeignKey("applications.id"))
    # What was sent to create or change the target, without payloads.
    settings: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AdminSession(Base):
    __tablename__ = "admin_sessions"

    # Only a hash, so that reading the database is not enough to use a session.
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    csrf_token: Mapped[str] = mapped_column(String(43))  # useless without the session's cookie
    # Of the password hash that was set at sign-in. Setting another one ends the session.
    password_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    read_only: Mapped[bool] = mapped_column(server_default=false())  # a demo visitor's
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LoginThrottle(Base):
    """Sign-in attempts in the current time window, for one address or for all of them."""

    __tablename__ = "login_throttle"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    attempts: Mapped[int]
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
