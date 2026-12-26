"""One sorted set of ready job IDs per queue. The lowest score is taken first."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

from redis import Redis

POP_SECONDS = 2


class Popped(NamedTuple):
    queue_id: UUID
    job_id: UUID
    score: float


def key(queue_id: UUID) -> str:
    return f"taskflow:ready:{queue_id}"


def push(redis: Redis, jobs: Iterable[tuple[UUID, UUID, datetime]]) -> int:
    """Add (job ID, queue ID, ready_at) entries, and return how many were not there yet.

    Adding the same job again changes nothing.
    """
    scores: defaultdict[UUID, dict[str, float]] = defaultdict(dict)
    for job_id, queue_id, ready_at in jobs:
        scores[queue_id][str(job_id)] = ready_at.timestamp()
    with redis.pipeline(transaction=False) as pipeline:
        for queue_id, members in scores.items():
            pipeline.zadd(key(queue_id), members)
        return sum(pipeline.execute())


def pop(redis: Redis, queue_ids: Iterable[UUID]) -> Popped | None:
    """Take the first job of the first queue that has one, waiting up to POP_SECONDS.

    The client's socket timeout must be longer than that. Otherwise it can give up just as Redis
    hands over an ID, and the ID is lost.
    """
    keys = {key(queue_id): queue_id for queue_id in queue_ids}
    reply: Any = redis.bzpopmin(list(keys), timeout=POP_SECONDS)
    if not reply:
        return None
    name, job_id, score = reply
    return Popped(keys[name.decode()], UUID(job_id.decode()), score)


def put_back(redis: Redis, popped: Popped) -> None:
    """Undo a pop. The original score gives the job its place back."""
    redis.zadd(key(popped.queue_id), {str(popped.job_id): popped.score})
