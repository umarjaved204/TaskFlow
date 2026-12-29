import math
import time
from uuid import UUID

from redis import Redis


def count_request(redis: Redis, application_id: UUID, limit: int) -> int:
    """Count a request of this minute. Return 0, or the seconds to wait if it is over the limit.

    Counting and reading are one step, so requests sent together can't slip past the limit.
    """
    minute, second = divmod(time.time(), 60)
    key = f"taskflow:requests:{application_id}:{minute:.0f}"
    with redis.pipeline() as pipeline:  # a transaction, so no counter is left without an expiry
        pipeline.incr(key)
        pipeline.expire(key, 120)
        count, _ = pipeline.execute()
    return math.ceil(60 - second) if count > limit else 0
