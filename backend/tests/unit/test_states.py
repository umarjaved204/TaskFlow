from taskflow.domain.states import TRANSITIONS, JobStatus, sources


def test_the_allowed_transitions_are_exactly_these() -> None:
    allowed = {(str(old), str(new)) for old, targets in TRANSITIONS.items() for new in targets}
    assert allowed == {
        ("scheduled", "pending"),
        ("scheduled", "cancelled"),
        ("pending", "queued"),
        ("pending", "running"),
        ("queued", "running"),
        ("queued", "pending"),
        ("running", "completed"),
        ("running", "retrying"),
        ("running", "failed"),
        ("running", "pending"),
        ("retrying", "pending"),
        ("failed", "pending"),
        ("pending", "cancelled"),
        ("queued", "cancelled"),
        ("running", "cancelled"),
        ("retrying", "cancelled"),
    }


def test_sources_are_the_reverse_of_the_transitions() -> None:
    assert sources(JobStatus.RUNNING) == [JobStatus.PENDING, JobStatus.QUEUED]
    assert sources(JobStatus.COMPLETED) == [JobStatus.RUNNING]
    assert sources(JobStatus.PENDING) == [
        JobStatus.SCHEDULED,
        JobStatus.QUEUED,
        JobStatus.RUNNING,
        JobStatus.RETRYING,
        JobStatus.FAILED,
    ]
