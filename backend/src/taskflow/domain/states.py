from enum import StrEnum


class JobStatus(StrEnum):
    SCHEDULED = "scheduled"  # submitted for later, and waits until ready_at
    PENDING = "pending"  # ready to run, not in Redis yet
    QUEUED = "queued"  # its ID has been pushed to Redis
    RUNNING = "running"  # one attempt holds the lease
    RETRYING = "retrying"  # failed, and waits until ready_at to be tried again
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# A failed job counts as finished, although a client can ask to run it again.
FINISHED = frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED})
UNFINISHED = frozenset(JobStatus) - FINISHED


class Overlap(StrEnum):
    """What a schedule does when it is due and one of its jobs is unfinished."""

    SKIP = "skip"  # leave this run out
    ALLOW = "allow"  # create another job


class FailureReason(StrEnum):
    """Why a failed job is not retried."""

    RETRIES_EXHAUSTED = "retries_exhausted"
    NON_RETRYABLE = "non_retryable"


class AttemptOutcome(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    RELEASED = "released"  # its worker shut down; this does not count as a failure
    CANCELLED = "cancelled"  # it did not succeed, and the job had been asked to stop


class WorkerState(StrEnum):
    """Never stored. It is worked out from what the worker last reported."""

    ACTIVE = "active"
    DRAINING = "draining"  # takes no more jobs, and lets the running ones finish
    STOPPED = "stopped"
    DEAD = "dead"  # silent for too long; it comes back if it was only frozen or cut off


TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.SCHEDULED: frozenset({JobStatus.PENDING, JobStatus.CANCELLED}),
    # A worker can claim a job before the dispatcher has marked it queued.
    JobStatus.PENDING: frozenset({JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.CANCELLED}),
    # Back to pending if a worker finds that the queue is paused.
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.PENDING, JobStatus.CANCELLED}),
    # Back to pending if its worker shuts down before the job is done.
    JobStatus.RUNNING: frozenset(
        {
            JobStatus.COMPLETED,
            JobStatus.RETRYING,
            JobStatus.FAILED,
            JobStatus.PENDING,
            JobStatus.CANCELLED,
        }
    ),
    JobStatus.RETRYING: frozenset({JobStatus.PENDING, JobStatus.CANCELLED}),
    JobStatus.COMPLETED: frozenset(),
    JobStatus.FAILED: frozenset({JobStatus.PENDING}),  # only if a client asks for it
    JobStatus.CANCELLED: frozenset(),
}


def sources(target: JobStatus) -> list[JobStatus]:
    """The states a job may be in just before it moves to the target state."""
    return [state for state in JobStatus if target in TRANSITIONS[state]]
