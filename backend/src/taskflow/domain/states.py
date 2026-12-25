from enum import StrEnum


class JobStatus(StrEnum):
    PENDING = "pending"  # ready to run, not in Redis yet
    QUEUED = "queued"  # its ID has been pushed to Redis
    RUNNING = "running"  # one attempt holds the lease
    COMPLETED = "completed"
    FAILED = "failed"


TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    # A worker can claim a job before the dispatcher has marked it queued.
    JobStatus.PENDING: frozenset({JobStatus.QUEUED, JobStatus.RUNNING}),
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING}),
    JobStatus.RUNNING: frozenset({JobStatus.COMPLETED, JobStatus.FAILED}),
    JobStatus.COMPLETED: frozenset(),
    JobStatus.FAILED: frozenset(),
}


def sources(target: JobStatus) -> list[JobStatus]:
    """The states a job may be in just before it moves to the target state."""
    return [state for state in JobStatus if target in TRANSITIONS[state]]
