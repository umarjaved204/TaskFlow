"""Measures how fast TaskFlow is, on a stack of its own. Prints Markdown.

From backend/: uv run python load/run.py [submissions] [throughput] [waiting] [limit] [deletion]
                    [--history JOBS]
"""

import argparse
import platform
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Event

from httpx2 import Client
from stack import PROJECT, LoadTestError, Stack, run

REPEATS = 3
QUEUES = [f"q{number}" for number in range(1, 9)]
LIMIT = 3
# Enough to be deleting still when the measurements end.
EXPIRED = 200_000
HELLO = '{"name": "Ada"}'
JOB = {"queue": "q1", "task": "hello", "payload": {"name": "Ada"}}


@dataclass
class Load:
    """What the stack was busy with during a run."""

    cpu: defaultdict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    waits: Counter[str] = field(default_factory=Counter)
    samples: int = 0
    most_running: int = 0

    def describe(self) -> tuple[str, str]:
        cpu = {name: statistics.mean(values) for name, values in self.cpu.items()}
        busiest = sorted(cpu, key=lambda name: -cpu[name])[:3]
        waits = [(wait, count / max(self.samples, 1)) for wait, count in self.waits.most_common(2)]
        return (
            ", ".join(f"{name} {cpu[name]:.0f}%" for name in busiest),
            ", ".join(f"{wait} {average:.1f}" for wait, average in waits if average >= 0.1)
            or "none",
        )


@contextmanager
def watching(stack: Stack, load: Load) -> Iterator[None]:
    done = Event()

    def watch_cpu() -> None:
        while not done.is_set():
            used: defaultdict[str, float] = defaultdict(float)
            lines = run(
                *("docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"),
                *stack.compose("ps", "--quiet").split(),
            )
            if done.is_set():
                return  # part of this sample is from after the run
            for line in lines.splitlines():
                name, percent = line.split()
                service = name.removeprefix(f"{PROJECT}-").rsplit("-", 1)[0]
                used[service] += float(percent.rstrip("%"))
            for service, total in used.items():
                load.cpu[service].append(total)

    def watch_postgres() -> None:
        with stack.connect() as connection:
            while not done.wait(0.1):
                load.samples += 1
                load.waits.update(
                    dict(
                        connection.execute(
                            """
                            SELECT wait_event_type || '/' || wait_event, count(*)
                            FROM pg_stat_activity
                            WHERE backend_type = 'client backend' AND state <> 'idle'
                                AND wait_event_type <> 'Client'
                            GROUP BY 1
                            """
                        ).fetchall()
                    )
                )
                [running] = connection.execute(
                    "SELECT count(*) FROM jobs WHERE status = 'running'"
                ).fetchall()
                load.most_running = max(load.most_running, running[0])

    with ThreadPoolExecutor(2) as pool:
        watchers = [pool.submit(watch_cpu), pool.submit(watch_postgres)]
        try:
            yield
        finally:
            done.set()
        for watcher in watchers:
            watcher.result()  # a watcher that failed must not go unnoticed


def spread(values: Sequence[float], unit: str = "") -> str:
    """The median of the runs, then the lowest and the highest."""
    low, middle, high = min(values), statistics.median(values), max(values)
    return f"{middle:.0f}{unit} ({low:.0f} to {high:.0f})"


def percentile(values: Sequence[float], percent: int) -> float:
    return statistics.quantiles(values, n=100, method="inclusive")[percent - 1]


def table(title: str, note: str, header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    lines = [header, ["---"] * len(header), *rows]
    print(f"\n## {title}\n\n{note}\n")
    print("\n".join(f"| {' | '.join(line)} |" for line in lines), flush=True)


def warm_up(stack: Stack) -> None:
    """The API answers its first requests several times slower. No worker may run yet."""
    with Client(headers=stack.headers, timeout=30) as http, ThreadPoolExecutor(4) as pool:
        for response in pool.map(lambda _: http.post(f"{stack.api}/jobs", json=JOB), range(300)):
            if response.status_code != 201:
                raise LoadTestError(f"A submission got {response.status_code}")
    stack.clear()


def submissions(stack: Stack) -> None:
    seconds = 6
    stack.start_workers(0)

    def client(until: float) -> list[float]:
        times = []
        with Client(headers=stack.headers, timeout=30) as http:
            while (started := time.perf_counter()) < until:
                response = http.post(f"{stack.api}/jobs", json=JOB)
                times.append((time.perf_counter() - started) * 1000)
                if response.status_code != 201:
                    raise LoadTestError(f"A submission got {response.status_code}")
        return times

    rows = []
    for clients in (1, 4, 16):
        rates, middles, highs, load = [], [], [], Load()
        for _ in range(REPEATS):
            stack.clear()
            with watching(stack, load), ThreadPoolExecutor(clients) as pool:
                started = time.perf_counter()
                until = started + seconds
                times = [t for part in pool.map(client, [until] * clients) for t in part]
                took = time.perf_counter() - started
            [(stored,)] = stack.query("SELECT count(*) FROM jobs WHERE id > %s", stack.since)
            if stored != len(times):
                raise LoadTestError(f"{len(times)} submissions were accepted, {stored} stored")
            rates.append(len(times) / took)
            middles.append(percentile(times, 50))
            highs.append(percentile(times, 95))
        rows.append(
            [
                *(str(clients), spread(rates), spread(middles, " ms"), spread(highs, " ms")),
                *load.describe(),
            ]
        )
    table(
        "Submissions",
        f"Clients that each send one job after another for {seconds} s. No worker runs.",
        ["Clients", "Jobs per second", "Median answer", "95th percentile", "CPU", "Waiting"],
        rows,
    )


def _jobs_per_second(stack: Stack) -> float:
    [(rate,)] = stack.query(
        "SELECT count(*) / extract(epoch FROM max(finished_at) - min(started_at))"
        " FROM job_attempts WHERE job_id > %s",
        stack.since,
    )
    return float(rate)


def throughput(stack: Stack) -> None:
    rows = []
    for workers, queues, jobs in (
        *((1, 1, 300), (4, 1, 450), (8, 1, 450)),
        *((1, 8, 300), (4, 8, 600), (8, 8, 600)),
    ):
        stack.start_workers(workers)
        rates, load = [], Load()
        for _ in range(REPEATS):
            stack.clear()
            with watching(stack, load):
                stack.add_jobs(jobs, QUEUES[:queues], "hello", HELLO)
                stack.finish(jobs)
            rates.append(_jobs_per_second(stack))
        rows.append([str(workers), str(queues), spread(rates), *load.describe()])
    table(
        "Throughput",
        "Jobs that do almost nothing, all waiting at the start. A worker has 4 slots.",
        ["Workers", "Queues", "Jobs per second", "CPU", "Waiting"],
        rows,
    )


def _waits(stack: Stack, rate: int, seconds: int) -> list[float]:
    """Submit jobs at a steady rate. Returns how many ms each waited for a worker."""
    jobs = rate * seconds
    with Client(headers=stack.headers, timeout=30) as http, ThreadPoolExecutor(16) as pool:
        started = time.perf_counter()

        def submit(number: int) -> float:
            """At its own time, however long the others take. Returns how late it was."""
            due = started + number / rate
            time.sleep(max(0, due - time.perf_counter()))
            late = time.perf_counter() - due
            if http.post(f"{stack.api}/jobs", json=JOB).status_code != 201:
                raise LoadTestError("A submission was refused")
            return late

        if (late := max(pool.map(submit, range(jobs)))) > 0.5:
            raise LoadTestError(f"{rate} jobs per second were too many: one was {late:.1f} s late")
        stack.finish(jobs)
    return [
        float(wait)
        for (wait,) in stack.query(
            "SELECT 1000 * extract(epoch FROM started_at - ready_at) FROM job_attempts"
            " WHERE job_id > %s",
            stack.since,
        )
    ]


def waiting(stack: Stack) -> None:
    seconds = 8
    stack.start_workers(4)
    rows = []
    for rate in (10, 30):
        middles, highs, load = [], [], Load()
        for _ in range(REPEATS):
            stack.clear()
            with watching(stack, load):
                waits = _waits(stack, rate, seconds)
            middles.append(percentile(waits, 50))
            highs.append(percentile(waits, 95))
        rows.append([str(rate), spread(middles, " ms"), spread(highs, " ms"), *load.describe()])
    table(
        "Waiting time",
        f"Jobs sent at a steady rate for {seconds} s to one queue with 4 workers. The time is "
        "from submission until a worker has claimed the job.",
        ["Jobs per second", "Median wait", "95th percentile", "CPU", "Waiting"],
        rows,
    )


def limit(stack: Stack) -> None:
    jobs, handler = 150, 0.1
    stack.start_workers(4)
    rates, load = [], Load()
    for _ in range(REPEATS):
        stack.clear()
        with watching(stack, load):
            stack.add_jobs(jobs, ["limited"], "sleep", f'{{"seconds": {handler}}}')
            stack.finish(jobs)
        rates.append(_jobs_per_second(stack))
    if load.most_running != LIMIT:
        raise LoadTestError(f"{load.most_running} jobs ran at once, not {LIMIT}")
    table(
        "A queue with a limit",
        f"Jobs of {handler} s in a queue limited to {LIMIT}, with 4 workers. Without any overhead "
        f"it would be {LIMIT / handler:.0f} per second.",
        ["Jobs per second", "Most at once", "CPU", "Waiting"],
        [[spread(rates), str(load.most_running), *load.describe()]],
    )


def deletion(stack: Stack) -> None:
    jobs, rate, seconds = 600, 30, 8
    stack.start_workers(4)
    # Without deletion and with it in turns, so that a change of the machine's speed hits both.
    results: dict[str, tuple[list[float], list[float], list[float], Load]] = {
        name: ([], [], [], Load()) for name in ("no", "yes")
    }
    speeds = []

    def measure(name: str) -> None:
        rates, middles, highs, load = results[name]
        with watching(stack, load):
            stack.add_jobs(jobs, QUEUES, "hello", HELLO)
            stack.finish(jobs)
            rates.append(_jobs_per_second(stack))
            stack.start_run()
            waits = _waits(stack, rate, seconds)
        middles.append(percentile(waits, 50))
        highs.append(percentile(waits, 95))

    for _ in range(REPEATS):
        stack.clear()
        measure("no")
        stack.add_history(EXPIRED, oldest=60, newest=31)
        young, _ = stack.history()
        stack.compose("restart", "scheduler")  # it deletes when it starts, then every hour
        started = _wait_for_deletion(stack, EXPIRED - 1)
        stack.start_run()
        measure("yes")
        if stack.history()[1] == 0:
            raise LoadTestError("The deletion ended before the measurement. Raise EXPIRED")
        speeds.append(EXPIRED / (_wait_for_deletion(stack, 0) - started))
        # The jobs of this run are younger than the history, and are counted from here on.
        if stack.history()[0] != young + jobs:
            raise LoadTestError("The deletion took jobs that should have stayed")
    table(
        "Deleting old jobs",
        f"{jobs} waiting jobs in {len(QUEUES)} queues, then {rate} per second to one queue "
        f"for {seconds} s, with 4 workers. Meanwhile the scheduler deletes {EXPIRED:,} jobs, or "
        f"has none to delete. It deleted {spread(speeds)} per second, and no others.",
        ["Deleting", "Jobs per second", "Median wait", "95th percentile", "CPU", "Waiting"],
        [
            [name, spread(rates), spread(middles, " ms"), spread(highs, " ms"), *load.describe()]
            for name, (rates, middles, highs, load) in results.items()
        ],
    )


def _wait_for_deletion(stack: Stack, left: int) -> float:
    """Until at most this many old jobs are left. Returns when that was."""
    deadline = time.monotonic() + 600
    while stack.history()[1] > left:
        if time.monotonic() > deadline:
            raise LoadTestError("The old jobs were not deleted")
        time.sleep(0.2)
    return time.monotonic()


MEASUREMENTS: dict[str, Callable[[Stack], None]] = {
    "submissions": submissions,
    "throughput": throughput,
    "waiting": waiting,
    "limit": limit,
    "deletion": deletion,
}


def describe_machine(history: int) -> None:
    commit = run("git", "rev-parse", "--short", "HEAD")
    changed = ", with uncommitted changes" if run("git", "status", "--porcelain") else ""
    cpus, memory = run("docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}").split()
    others = len(run("docker", "ps", "--quiet").split())
    print(
        f"""# Load test

- Date: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC
- Commit: {commit}{changed}
- Machine: {platform.system()}, {cpus} CPUs and {int(memory) / 2**30:.1f} GB for Docker. The load \
comes from the same machine
- Other containers running: {others}
- API rate limit: off
- Finished jobs in the table from the start: {history:,}

Each number is the median of {REPEATS} runs, with the lowest and highest in brackets. CPU is the \
average during the runs, where 100% is one core. "Waiting" is the average number of database \
sessions held up, and by what.""",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure TaskFlow on a stack of its own.")
    parser.add_argument("measurements", nargs="*", help=f"any of {', '.join(MEASUREMENTS)}")
    parser.add_argument(
        "--history", type=int, default=0, metavar="JOBS", help="finished jobs to start with"
    )
    arguments = parser.parse_args()
    chosen = arguments.measurements or list(MEASUREMENTS)
    if unknown := set(chosen) - set(MEASUREMENTS):
        parser.error(f"unknown: {', '.join(sorted(unknown))}")
    try:
        describe_machine(arguments.history)
        queues: dict[str, dict[str, object]] = {name: {} for name in QUEUES}
        queues["limited"] = {"concurrency_limit": LIMIT}
        with Stack(queues, arguments.history) as stack:
            warm_up(stack)
            for name in chosen:
                started = time.monotonic()
                MEASUREMENTS[name](stack)
                print(f"{name}: {time.monotonic() - started:.0f} s", file=sys.stderr)
    except LoadTestError as error:
        print(f"Load test failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
