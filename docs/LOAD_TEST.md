# Load test

How fast TaskFlow was on one laptop, what held it back, and what makes it faster. **These numbers are not a promise for other machines.** Run the test on yours: one command does it, see [How it was measured](#how-it-was-measured).

- **One queue starts about 100 jobs a second,** however many workers there are. Its jobs start one after another.
- **Eight queues reach about 200 a second** on this laptop.
- **One API process accepts about 50 jobs a second.** Its CPU is the limit.
- **A job waits about 35 ms for a free worker** when 30 arrive each second.
- **A million finished jobs in the table make no measurable difference,** and neither does deleting old ones meanwhile.

## Results

Two runs with an empty table and two with a million finished jobs, taking turns. Each number is the median of three measurements. Within a run, jobs per second stayed within 20% of the median. Differences of that size between columns mean nothing.

### Submissions

Clients that each send one small job after another for 6 seconds. Jobs accepted per second:

| Clients | Empty, run 1 | Empty, run 2 | Million, run 1 | Million, run 2 |
|---|---|---|---|---|
| 1 | 29 | 33 | 34 | 31 |
| 4 | 47 | 46 | 48 | 44 |
| 16 | 48 | 51 | 54 | 48 |

Median time for an answer:

| Clients | Empty, run 1 | Empty, run 2 | Million, run 1 | Million, run 2 |
|---|---|---|---|---|
| 1 | 31 ms | 29 ms | 28 ms | 31 ms |
| 4 | 82 ms | 84 ms | 81 ms | 88 ms |
| 16 | 326 ms | 305 ms | 290 ms | 322 ms |

**What limits it:** the API process, which used 130 to 145% of one core with 4 or more clients, while Postgres used less than 40%. From then on, more clients only wait longer.

### Throughput

Jobs that do almost nothing, all waiting at the start. Each worker has 4 slots. Jobs finished per second:

| Workers | Queues | Empty, run 1 | Empty, run 2 | Million, run 1 | Million, run 2 |
|---|---|---|---|---|---|
| 1 | 1 | 57 | 66 | 57 | 67 |
| 4 | 1 | 81 | 98 | 96 | 105 |
| 8 | 1 | 86 | 96 | 96 | 100 |
| 1 | 8 | 58 | 63 | 61 | 66 |
| 4 | 8 | 160 | 185 | 172 | 177 |
| 8 | 8 | 180 | 208 | 232 | 197 |

**What limits it:** with one queue, the lock that makes its jobs [start one after another](DEVELOPMENT.md#claiming), which keeps pauses and limits exact. With 4 workers about 10 slots were waiting for it at any time, and with 8 workers about 24. With 8 queues and 8 workers, the containers used 8 to 9 of the 12 logical CPUs and some slots still waited for a queue, so probably both hold it back.

### Waiting time

Jobs sent at a steady rate for 8 seconds to one queue with 4 workers. From submission until a worker has claimed the job:

| Jobs per second | | Empty, run 1 | Empty, run 2 | Million, run 1 | Million, run 2 |
|---|---|---|---|---|---|
| 10 | Median | 34 ms | 30 ms | 29 ms | 35 ms |
| 10 | 95th percentile | 53 ms | 47 ms | 50 ms | 51 ms |
| 30 | Median | 36 ms | 35 ms | 33 ms | 32 ms |
| 30 | 95th percentile | 68 ms | 68 ms | 70 ms | 69 ms |

These workers had free slots. If all slots are busy, a job waits until one is free.

### A queue with a limit

Jobs of 0.1 seconds in a queue [limited](DEVELOPMENT.md#concurrency-limits) to 3 at once, with 4 workers: 21 or 22 jobs a second in all four runs, and never more than 3 seen at once. Without any overhead it would be 30, so each job held its place about 40 ms longer than it ran. That matters for very short jobs only.

### While old jobs are deleted

A table with a million finished jobs that stay, and 200,000 that are [due for deletion](DEVELOPMENT.md#deleting-old-records). With 4 workers, 600 jobs in 8 queues, then 30 jobs a second to one queue. The median of three measurements, with the lowest and highest:

| Deleting | Jobs finished per second | Median wait | 95th percentile |
|---|---|---|---|
| No | 167 (166 to 173) | 30 ms (29 to 34) | 67 ms (63 to 94) |
| Yes | 161 (154 to 164) | 38 ms (36 to 48) | 65 ms (64 to 130) |

About 6,700 old jobs were deleted per second. All that were due went, and no others.

## How to go faster

1. **Work out how many slots your jobs need.** Slots divided by the seconds a job takes is the most they can finish each second: 8 slots and jobs of 2 seconds give 4. Most real jobs take far longer than the ones here, so slots run out first. Add workers with `docker compose up --detach --scale worker=4`.
2. **Split a queue that has to start close to 100 jobs a second.** More workers don't help there: going from 4 to 8 changed nothing with one queue. With 4 workers, 8 queues finished nearly twice as many jobs as one did.
3. **Stop adding workers when the CPU is busy.** With 8 queues, going from 4 to 8 workers gave less than a fifth more on this laptop. Jobs that mostly wait, for example for another service, leave room for more slots than jobs that compute.
4. **Send fewer, larger jobs** if submissions are the limit. By default, an application may send only [20 requests a second](DEVELOPMENT.md#rate-limit) anyway, which is less than the API can take.

## How it was measured

| | |
|---|---|
| Date | 30 December 2026 |
| Code | Commit `5f7e82a`. Only the load test tool was changed after it |
| Machine | Laptop with an Intel Core i5-1235U (12 logical CPUs) and 16 GB, Windows 11 |
| Docker | Docker Desktop, 12 CPUs and 7.6 GB, no other containers running |
| Settings | The defaults, but without the API rate limit, and with a job limit too high to reach |

From `backend/`:

```sh
uv run python load/run.py
uv run python load/run.py --history 1000000
```

The first command starts with an empty table, the second with a million finished jobs. In three of the four runs, `deletion` was left out. [How the tool works](DEVELOPMENT.md#load-tests) is described with the other checks. A run fails if a job is lost or runs twice.

What to keep in mind:

- The clients, the API, the workers, Postgres and Redis all shared one laptop, so they took CPU from each other.
- Payloads were tiny. Large ones take the API longer.
- The runs were short, a few seconds each. They don't show what happens after hours of full load.
- The API was warmed up first. Just after a start it answers several times slower for a few seconds.
- The million finished jobs were written straight into the database and had small payloads and results.
- Running more than one API process, and Postgres on a machine of its own, were not measured.
