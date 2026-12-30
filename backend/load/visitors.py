"""Measures how many visitors a public demo can take, without changing anything on the server.

From backend/: uv run python load/visitors.py https://taskflow.example.com

It is one demo visitor who asks as fast as possible. It stays below the limit for one address, which
is 600 requests a minute, so wait a minute before you run it again or open the demo yourself.
"""

import ssl
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from httpx2 import Client

ADMIN = "/api/admin/v1"
REQUESTS = 500
AT_ONCE = 20
# Of one open tab, which repeats each of its three or so requests every 2 seconds.
REQUESTS_OF_A_TAB = 100 / 60


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    url = sys.argv[1].rstrip("/")
    with Client(
        base_url=url, headers={"Origin": url}, timeout=30, verify=ssl.create_default_context()
    ) as client:
        client.post(f"{ADMIN}/session/demo").raise_for_status()
        applications = client.get(f"{ADMIN}/applications").raise_for_status().json()["items"]
        paths = [f"{ADMIN}/{name}" for name in ("overview", "readiness", "workers", "applications")]
        for application in applications[:1]:
            paths += [
                f"{ADMIN}/applications/{application['id']}/{name}" for name in ("jobs", "queues")
            ]

        def ask(number: int) -> tuple[int, float]:
            started = time.perf_counter()
            status = client.get(paths[number % len(paths)]).status_code
            return status, time.perf_counter() - started

        with ThreadPoolExecutor(AT_ONCE) as pool:
            list(pool.map(ask, range(AT_ONCE)))  # opens the connections
            started = time.perf_counter()
            answers = list(pool.map(ask, range(REQUESTS)))
            seconds = time.perf_counter() - started

    statuses = Counter(status for status, _ in answers)
    if set(statuses) != {200}:
        sys.exit(f"Not every request was answered: {dict(statuses)}. With 429, wait a minute.")
    times = sorted(1000 * duration for _, duration in answers)
    rate = REQUESTS / seconds
    print(f"{rate:.0f} requests a second, {AT_ONCE} at a time")
    print(f"Half took under {statistics.median(times):.0f} ms, 95% under {times[475]:.0f} ms")
    print(f"That is about {rate / REQUESTS_OF_A_TAB:.0f} open tabs at once")


if __name__ == "__main__":
    main()
