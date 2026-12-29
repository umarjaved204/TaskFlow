class NotFoundError(Exception):
    """The named thing does not exist, or is not visible to the caller."""


class ConflictError(Exception):
    """The change clashes with something that already exists."""

    code = "conflict"


class IdempotencyKeyReusedError(Exception):
    """The idempotency key already belongs to a job that was submitted with another body."""


class QueueLimitError(ConflictError):
    """The application already has as many queues as it may have."""

    code = "queue_limit_reached"


class ScheduleLimitError(ConflictError):
    """The application already has as many schedules as it may have."""

    code = "schedule_limit_reached"


class JobLimitError(ConflictError):
    """The application already has as many unfinished jobs as it may have."""

    code = "job_limit_reached"


class TooManyAttemptsError(Exception):
    """Sign-in is refused for a while, whether or not the password is right."""
