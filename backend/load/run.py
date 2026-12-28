"""Measures how fast TaskFlow is, on a stack of its own. Prints Markdown.

From backend/: uv run python load/run.py [submissions] [throughput] [waiting] [limit]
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
            [(stored,)] = stack.query("SELECT count(*) FROM jobs")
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
        "SELECT count(*) / extract(epoch FROM max(finished_at) - min(started_at)) FROM job_attempts"
    )
    return float(rate)


def throughput(stack: Stack) -> None:
    rows = []
    for workers, queues, jobs in ((1, 1, 300), (4, 1, 450), (4, 8, 600)):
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


def waiting(stack: Stack) -> None:
    seconds = 8
    stack.start_workers(4)
    rows = []
    for rate in (10, 30):
        jobs = rate * seconds
        middles, highs, load = [], [], Load()
        for _ in range(REPEATS):
            stack.clear()
            with (
                watching(stack, load),
                Client(headers=stack.headers, timeout=30) as http,
                ThreadPoolExecutor(16) as pool,
            ):
                started = time.perf_counter()

                def submit(
                    number: int, rate: int = rate, started: float = started, http: Client = http
                ) -> float:
                    """At its own time, however long the others take. Returns how late it was."""
                    due = started + number / rate
                    time.sleep(max(0, due - time.perf_counter()))
                    late = time.perf_counter() - due
                    if http.post(f"{stack.api}/jobs", json=JOB).status_code != 201:
                        raise LoadTestError("A submission was refused")
                    return late

                if max(pool.map(submit, range(jobs))) > 0.5:
                    raise LoadTestError(f"The API could not take {rate} jobs per second")
                stack.finish(jobs)
            waits = [
                float(wait)
                for (wait,) in stack.query(
                    "SELECT 1000 * extract(epoch FROM started_at - ready_at) FROM job_attempts"
                )
            ]
            middles.append(percentile(waits, 50))
            highs.append(percentile(waits, 95))
        rows.append([str(rate), spread(middles, " ms"), spread(highs, " ms"), *load.describe()])
    table(
        "Waiting time",
        f"Jobs sent at a steady rate for {seconds} s to one queue with 4 workers. The time is "
        "from submission until a worker begins to claim the job.",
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


MEASUREMENTS: dict[str, Callable[[Stack], None]] = {
    "submissions": submissions,
    "throughput": throughput,
    "waiting": waiting,
    "limit": limit,
}


def describe_machine() -> None:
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

Each number is the median of {REPEATS} runs, with the lowest and highest in brackets. CPU is the \
average during the runs, where 100% is one core. "Waiting" is the average number of database \
sessions held up, and by what.""",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure TaskFlow on a stack of its own.")
    parser.add_argument("measurements", nargs="*", help=f"any of {', '.join(MEASUREMENTS)}")
    chosen = parser.parse_args().measurements or list(MEASUREMENTS)
    if unknown := set(chosen) - set(MEASUREMENTS):
        parser.error(f"unknown: {', '.join(sorted(unknown))}")
    try:
        describe_machine()
        queues: dict[str, dict[str, object]] = {name: {} for name in QUEUES}
        with Stack({**queues, "limited": {"concurrency_limit": LIMIT}}) as stack:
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
