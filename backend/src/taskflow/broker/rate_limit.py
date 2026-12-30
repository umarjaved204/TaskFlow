import math
import time

from redis import Redis


def count_request(redis: Redis, caller: object, limit: int, weight: int = 1) -> int:
    """Count a request of this minute. Return 0, or the seconds to wait if it is over the limit.

    The caller is an application's ID, or any other text that tells callers apart.

    A weight counts as that many requests, but never as more than a whole limit, or a large one
    could never pass.

    Counting and reading are one step, so requests sent together can't slip past the limit.
    """
    minute, second = divmod(time.time(), 60)
    key = f"taskflow:requests:{caller}:{minute:.0f}"
    with redis.pipeline() as pipeline:  # a transaction, so no counter is left without an expiry
        pipeline.incrby(key, min(weight, limit))
        pipeline.expire(key, 120)
        count, _ = pipeline.execute()
    return math.ceil(60 - second) if count > limit else 0
