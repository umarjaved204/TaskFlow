"""One sorted set of ready job IDs per queue. The lowest score is taken first."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from redis import Redis


def key(queue_id: UUID) -> str:
    return f"taskflow:ready:{queue_id}"


def push(redis: Redis, jobs: Iterable[tuple[UUID, UUID, datetime]]) -> None:
    """Add (job ID, queue ID, ready_at) entries. Adding the same job again changes nothing."""
    scores: defaultdict[UUID, dict[str, float]] = defaultdict(dict)
    for job_id, queue_id, ready_at in jobs:
        scores[queue_id][str(job_id)] = ready_at.timestamp()
    with redis.pipeline(transaction=False) as pipeline:
        for queue_id, members in scores.items():
            pipeline.zadd(key(queue_id), members)
        pipeline.execute()
