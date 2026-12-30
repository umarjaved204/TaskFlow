# Architecture

TaskFlow has one rule: **Postgres decides, Redis suggests.** An ID in Redis only means that a job may be ready. A worker owns the job only once a Postgres transaction says so.

This page explains the design and its reasons. The details of each part are in [DEVELOPMENT.md](DEVELOPMENT.md).

## The parts

```mermaid
flowchart TB
    client[Client apps] -- API key --> api
    browser[Dashboard in a browser] -- admin session --> api
    api[API] -- "1. commit the job" --> pg[(PostgreSQL<br>source of truth)]
    api -- "2. push its ID" --> redis[(Redis<br>ready job IDs)]
    redis -- "3. pop an ID" --> worker[Workers<br>one process per slot]
    worker -- "4. claim, renew, finish" --> pg
    scheduler[Scheduler] -- "due jobs, lost jobs, old records" --> pg
    scheduler -- "push whatever is missing" --> redis
```

| Part | What it does |
|---|---|
| API | Checks keys and requests, stores jobs, and serves the dashboard |
| Scheduler | Starts delayed jobs, retries and schedules when they are due. Takes jobs back from lost workers, repairs Redis and deletes old records |
| Workers | Run the handlers. Each slot has a child process of its own, which runs one job at a time |
| PostgreSQL | Holds everything that must not be lost: jobs, attempts, queues, schedules, keys and the audit log |
| Redis | Holds one sorted set of ready job IDs for each queue, and the counters of the rate limit |

The API, the scheduler and the workers are separate processes built from one Python package. Several schedulers can run side by side without a leader, because each locks the rows it works on and passes over those that another has locked.

### What if one is gone?

| Gone | What happens |
|---|---|
| Redis | Submissions still succeed, and running jobs finish. New ones wait as `pending`. Its data is rebuilt from Postgres, so it needs no backup |
| Postgres | Everything stops until it is back. It is the only part whose data must be [backed up](OPERATIONS.md#backups) |
| Scheduler | Ready jobs still run. Delayed jobs, retries, schedules and the recovery of lost jobs wait |
| All workers | Jobs are accepted and wait |

## The life of a job

```mermaid
stateDiagram-v2
    [*] --> scheduled: run later
    [*] --> pending: run now
    scheduled --> pending: due
    pending --> queued: pushed
    pending --> running: claimed early
    queued --> running: claimed
    queued --> pending: refused
    running --> completed: success
    running --> retrying: error, timeout or lost worker
    retrying --> pending: wait is over
    running --> failed: no retries left
    running --> pending: worker shuts down
    failed --> pending: retried by hand
    completed --> [*]
```

Any unfinished job can also become `cancelled`. Every change is an `UPDATE` that names the states it may start from. If it changes no row, another process got there first.

- **A job is `pending` until its ID is in Redis.** That makes the job's own row the record of what still has to be pushed. If the API dies between the commit and the push, the scheduler finds the job and pushes it.
- **A refused job is parked.** If a worker pops an ID and the queue is paused or full, the job goes back to `pending`, not back into Redis. Otherwise workers would pop it again at once, in an endless loop.
- **There is no separate dead-letter queue.** `failed` is that list, so the two can't disagree.

## How a job is not lost

A worker that claims a job gets a **lease** of 30 seconds and renews it every 10. If the worker dies, the lease ends, and the scheduler counts a failure and has the job tried again.

A worker can also be frozen or cut off, and come back while another one already runs its job. Two rules handle that:

1. **Every claim raises the job's `attempt` number**, and a worker can only write with the number it got. A late result changes no row, so it can't overwrite a newer one.
2. **A worker stops its own job after 25 seconds without a renewal**, before the lease ends. It measures from when the renewal was sent, by a clock that never jumps, so a slow answer can't make it wait too long.

| What breaks | What brings the job back |
|---|---|
| The API dies after storing the job | The scheduler pushes it, within about a second |
| A worker dies after popping an ID | The scheduler pushes every `queued` job again, every 30 seconds |
| A worker dies during a job | The lease ends after at most 30 seconds, and the job is retried |
| A worker dies after the work, before storing the result | The same, so **the job runs twice** |
| Redis loses its data | The scheduler pushes the jobs again, within about 30 seconds |
| A job crashes its worker every time | Each crash counts as a failure, so the job ends as `failed` |

## What TaskFlow promises

**An accepted job runs at least once, unless it is cancelled first.** It can run more than once, and after a freeze two attempts can even overlap for a moment.

"Exactly once" isn't possible: TaskFlow can't store its result and complete an outside effect, such as sending an email, in one step. So [handlers must be safe to run twice](DEVELOPMENT.md#handlers-that-are-safe-to-run-twice).

The order within a queue is by priority and waiting time, but it is not strict.

## Decisions

| Decision | Why | Not chosen |
|---|---|---|
| Redis next to Postgres | Workers wait for work without polling, and get it in priority order. The cost is that two stores must be kept in step | Postgres alone with `SKIP LOCKED`, which would also work at moderate scale |
| Store first, push second | A crash in between only delays a job | Redis first, which could lose one |
| Leases in Postgres | Who owns a job changes in the same transaction as its state | Locks in Redis, which could disagree with it |
| One process for each slot | Python can't stop a thread. A process can be killed at a timeout | Threads or `asyncio`, whose timeouts blocking code ignores |
| Child processes start with `spawn` | A forked child could inherit locks and connections in use. It also works the same on Windows and Linux | `fork` |
| Each claim locks its queue | A pause or limit then holds exactly. The cost is a top speed of [about 100 job starts a second for each queue](LOAD_TEST.md), measured on a laptop | Checks without a lock, which could start a job just after a pause |
| Priorities age: one level is worth 60 seconds | Low priorities always get their turn. The cost is that priority 9 overtakes only 9 minutes of waiting | Strict priorities, which can starve jobs |
| Ordinary routes in threads, not `async` | Simple transactions, and a slow query doesn't hold up other requests | `async` throughout |
| The dashboard asks again every 2 seconds | Nothing to reconnect after a restart | WebSockets |
| Workers are trusted | They connect directly to Postgres and Redis, with [limited rights](DEVELOPMENT.md#database-roles) | A gateway for workers that customers run |
| One admin password | Enough for one operator | User accounts and roles |

## Data

```mermaid
erDiagram
    applications ||--o{ api_keys : has
    applications ||--o{ queues : has
    applications ||--o{ audit_log : "is changed in"
    queues ||--o{ jobs : holds
    queues ||--o{ schedules : "is used by"
    schedules |o--o{ jobs : creates
    jobs ||--o{ job_attempts : has
    workers ||--o{ job_attempts : runs
```

Two more tables stand alone: `admin_sessions` and `login_throttle`.

- **Applications are kept apart by the key.** The application always comes from the API key, never from the request. Another application's job is "not found". In the database, a foreign key over two columns stops a job from using another application's queue.
- **Two numbers count tries.** `attempt` goes up with every claim and never resets. `failure_count` uses up the retries, and a retry by hand sets it back to 0.
- **A schedule can't fire twice for the same time**, because the schedule and the time are unique together.
- **Finished jobs are deleted** [after 30 days](DEVELOPMENT.md#deleting-old-records), so the tables don't grow forever.

## Limits of this design

- Postgres is a single point of failure. There is no automatic failover.
- One queue has a top speed, because its claims take turns. [More queues are faster](LOAD_TEST.md#how-to-go-faster).
- Queues take turns, applications don't: one with more queues gets a larger share of the workers.
- Long jobs from one queue can fill every slot. [Limit the queue](DEVELOPMENT.md#concurrency-limits), or [keep a worker free](DEVELOPMENT.md#limiting-a-worker-to-queues) for others.
- There are no workflows, where one job waits for another.

The security risks that remain are in [SECURITY.md](../SECURITY.md).

## Where things are

| Folder in `backend/src/taskflow/` | Contents |
|---|---|
| `domain/` | Rules without any database: states, retry delays, cron, names |
| `engine/` | What moves jobs: submit, dispatch, claim, finish, reap |
| `services/` | Applications, keys, queues, schedules, statistics, deleting old records |
| `api/` | Routes for clients (`v1/`) and for the dashboard (`admin/`) |
| `worker/`, `scheduler/` | The two background programs |
| `broker/`, `db/` | Access to Redis and Postgres |

The dashboard is in `frontend/`, and the migrations are in `backend/migrations/`.
