# TaskFlow

A distributed background job processing platform: applications submit jobs over a REST API, and independent worker processes run them and store the results.

**In 80 seconds:** a worker is killed in the middle of a job, and another one finishes it. It is a recording of the real system. Waits are sped up only where it says so. There is no sound.

https://github.com/user-attachments/assets/572bbf6b-694b-4c21-843e-2235fbefeae0

- **Jobs are not lost.** Failed jobs are retried, and jobs come back by themselves after a worker crash or a Redis restart.
- **Jobs run when you want.** Now, at a set time, or again and again on a cron schedule. Queues can be paused and limited.
- **You can see what happens.** One admin can see and run all of it from a browser.
- **It is tested where it is hard.** The tests kill workers, freeze them and stop Redis while jobs run. A [load test](docs/LOAD_TEST.md) shows how fast it is, and what limits it.

It is a personal project for one operator, not a hosted service. Its author has reviewed its security, but nobody independent has: see [SECURITY.md](SECURITY.md).

| Part | Technology |
|---|---|
| API | Python 3.12, FastAPI, SQLAlchemy 2, Alembic |
| Source of truth | PostgreSQL 18 |
| Dispatch index | Redis 8 |
| Dashboard | React, TypeScript, Vite, Tailwind CSS |

## Run it

You need Docker with Compose.

1. Copy `.env.example` to `.env` and set its five passwords, each to a different one. Use only letters and digits.
2. Start it: `docker compose up --build --detach --wait`
3. Check it: open <http://127.0.0.1:8000/readyz>. API docs are at <http://127.0.0.1:8000/docs>.
4. To use the dashboard at <http://127.0.0.1:8000>, [set its password](docs/DEVELOPMENT.md#admin-sign-in).

## Run a job

These commands are for a POSIX shell; on Windows, use Git Bash. Compose starts one worker with the tasks in [example_tasks.py](backend/examples/example_tasks.py).

1. Create an application and an API key. The key is shown once.

   ```sh
   docker compose exec api python -m taskflow.admin create-app shop
   docker compose exec api python -m taskflow.admin create-key shop laptop
   KEY=paste-the-key-here
   ```

2. Create a queue, then submit a job to it:

   ```sh
   curl http://127.0.0.1:8000/api/v1/queues -H "Authorization: Bearer $KEY" \
     --json '{"name": "emails"}'
   curl http://127.0.0.1:8000/api/v1/jobs -H "Authorization: Bearer $KEY" \
     --json '{"queue": "emails", "task": "hello", "payload": {"name": "Ada"}}'
   ```

3. Read the result, using the `id` from the last response. The first job on a new queue can take a few seconds.

   ```sh
   curl http://127.0.0.1:8000/api/v1/jobs/JOB_ID -H "Authorization: Bearer $KEY"
   ```

To run more workers: `docker compose up --detach --scale worker=3`. To keep a worker free for certain queues, [limit it to them](docs/DEVELOPMENT.md#limiting-a-worker-to-queues). To write your own tasks, see [Handlers](docs/DEVELOPMENT.md#handlers).

## Decide when jobs run

- **Later.** Submit the job with a [`run_at`](docs/DEVELOPMENT.md#delayed-jobs) time.
- **Again and again.** Create a [schedule](docs/DEVELOPMENT.md#recurring-schedules). This one runs at 09:30 on weekdays, Berlin time:

  ```sh
  curl http://127.0.0.1:8000/api/v1/schedules -H "Authorization: Bearer $KEY" \
    --json '{"name": "greeting", "cron": "30 9 * * MON-FRI", "timezone": "Europe/Berlin",
             "queue": "emails", "task": "hello", "payload": {"name": "Ada"}}'
  ```

- **Sooner.** Give the job a [`priority`](docs/DEVELOPMENT.md#priorities) from 0 to 9. Each level is a head start of one minute, so in a long backlog even priority 9 waits. Put urgent work in a queue of its own.
- **Not too many at once.** Set a queue's [`concurrency_limit`](docs/DEVELOPMENT.md#concurrency-limits), for example to protect a service that the jobs call:

  ```sh
  curl -X PATCH http://127.0.0.1:8000/api/v1/queues/emails -H "Authorization: Bearer $KEY" \
    --json '{"concurrency_limit": 3}'
  ```

- **Not now.** [Pause](docs/DEVELOPMENT.md#pausing-a-queue) the queue. Jobs are still accepted, and run after you resume it.

## When things go wrong

- **A job fails.** It is tried again after a growing delay, 5 more times by default. Set `max_retries` on the job or its queue to change that. A job that uses up its retries is `failed`. List those with `GET /api/v1/jobs?status=failed`, and run one again with `POST /api/v1/jobs/JOB_ID/retry`.
- **A worker dies.** Another one runs its jobs again, after about half a minute. **So a job can run more than once.** Write [handlers that are safe to run twice](docs/DEVELOPMENT.md#handlers-that-are-safe-to-run-twice).
- **You are not sure that a submission arrived.** Send it with an `Idempotency-Key` header, and then you can safely send it again:

  ```sh
  curl http://127.0.0.1:8000/api/v1/jobs -H "Authorization: Bearer $KEY" \
    -H "Idempotency-Key: welcome-ada" \
    --json '{"queue": "emails", "task": "hello", "payload": {"name": "Ada"}}'
  ```

- **You change your mind.** Cancel the job. If it is running, it stops within about 11 seconds, unless it finishes first:

  ```sh
  curl -X POST http://127.0.0.1:8000/api/v1/jobs/JOB_ID/cancel -H "Authorization: Bearer $KEY"
  ```

- **A TaskFlow process stops by itself.** Compose starts it again.

## Dashboard

Open <http://127.0.0.1:8000> and sign in with [the password you set](docs/DEVELOPMENT.md#admin-sign-in). There is one admin, who sees every application, including its payloads and results. The screens refresh every 2 seconds, and Analytics every 30.

![The Overview screen: running jobs, busy slots and the last hour](docs/images/overview.png)

| | |
|---|---|
| ![The Jobs screen, with one application's jobs in several states](docs/images/jobs.png) | ![The page of one failed job, with its error and attempts](docs/images/job.png) |
| ![The Analytics screen, with runs, failure rate and times](docs/images/analytics.png) | ![The Queues screen, with a paused and a limited queue](docs/images/queues.png) |

| Screen | What it is for |
|---|---|
| Overview | What is happening now, how the last hour went, and whether Postgres and Redis are up |
| Analytics | Runs, failure rate, and waiting and running times over an hour, a day or a week |
| Workers | Which workers are alive, and the jobs each one is running |
| Applications | Create an application, manage its API keys, or [disable it](docs/DEVELOPMENT.md#disabling-an-application) |
| Audit log | Who changed what and when, and when the admin signed in |
| Jobs | One application's jobs, by queue and state |
| Job | Its payload, its result or error, and every attempt. Cancel or retry it here |
| Failed jobs | Jobs that will not be tried again by themselves, with a button to retry them |
| Queues | Pause, resume or change a queue, and see how much is waiting |
| Schedules | See the next run. Pause, resume or delete a schedule |

Compose publishes TaskFlow only on this machine. To open it to others, put it [behind HTTPS](docs/DEVELOPMENT.md#behind-https).

## API

Send the key as `Authorization: Bearer <key>`. An application sees only its own queues and jobs. Full schemas are at `/docs`.

| Request | What it does |
|---|---|
| `POST /api/v1/queues` | Create a queue: `name`, optional `default_timeout_seconds` (300), [`concurrency_limit`](docs/DEVELOPMENT.md#concurrency-limits) (1 to 1000, or no limit) and [retry settings](docs/DEVELOPMENT.md#retries) |
| `GET /api/v1/queues` | List queues |
| `GET /api/v1/queues/{name}` | Get one queue |
| `PATCH /api/v1/queues/{name}` | [Change](docs/DEVELOPMENT.md#changing-a-queue) its timeout, concurrency limit and retry settings. Fields you leave out stay as they are |
| `POST /api/v1/queues/{name}/pause` | [Pause](docs/DEVELOPMENT.md#pausing-a-queue) a queue: no more of its jobs start |
| `POST /api/v1/queues/{name}/resume` | Let them start again |
| `POST /api/v1/jobs` | Submit a job: `queue`, `task`, optional `payload` (any JSON up to 256 KB), `timeout_seconds` (1 to 3600), `max_retries` (0 to 20), [`priority`](docs/DEVELOPMENT.md#priorities) (0 to 9) and [`run_at`](docs/DEVELOPMENT.md#delayed-jobs), to run it later. With an `Idempotency-Key` header, sending it again is [safe](docs/DEVELOPMENT.md#idempotency-keys) |
| `GET /api/v1/jobs` | List jobs, newest first. Filter with `queue` and `status`; page with `limit` and `cursor` |
| `GET /api/v1/jobs/{id}` | Get one job, with its payload and its result or error |
| `GET /api/v1/jobs/{id}/attempts` | List each time a worker ran the job, and how it ended |
| `POST /api/v1/jobs/{id}/cancel` | [Cancel](docs/DEVELOPMENT.md#cancelling) a job. `200` if it is cancelled, `202` if it is running and will be stopped |
| `POST /api/v1/jobs/{id}/retry` | [Run a failed job again](docs/DEVELOPMENT.md#failed-jobs), with all of its retries |
| `POST /api/v1/schedules` | Create a [recurring schedule](docs/DEVELOPMENT.md#recurring-schedules): `name`, `cron`, optional `timezone` (UTC) and `overlap` (`skip` or `allow`), and the same fields as a job except `run_at` |
| `GET /api/v1/schedules` | List schedules |
| `GET /api/v1/schedules/{name}` | Get one schedule, with its payload and `next_run_at` |
| `POST /api/v1/schedules/{name}/pause`, `/resume` | Pause it, or carry on from now |
| `DELETE /api/v1/schedules/{name}` | Delete it. Its jobs stay |

A job is `scheduled`, `pending`, `queued`, `running`, `retrying`, `completed`, `failed` or `cancelled`. Finished jobs are [deleted after 30 days](docs/DEVELOPMENT.md#deleting-old-records), unless you change that. An application can send [1,200 requests a minute](docs/DEVELOPMENT.md#rate-limit), where large ones count as several and polling for a result counts too. After that it gets `429`. It can have [10,000 unfinished jobs](docs/DEVELOPMENT.md#job-limit), and after that new ones get `409`. Errors share [one format](docs/DEVELOPMENT.md#errors).

## Documentation

| Page | What is in it |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | How it is built and why, what happens when a part fails, and its limits |
| [Operations](docs/OPERATIONS.md) | Backup and restore, upgrades, handling more jobs, and finding out what is wrong |
| [Public demo](docs/DEPLOY.md) | How to put a read-only demo on a free server, step by step |
| [Development](docs/DEVELOPMENT.md) | Every feature in detail, configuration, tests and migrations |
| [Load test](docs/LOAD_TEST.md) | How fast it was on one laptop, and how to make it faster |
| [Security](SECURITY.md) | Who is trusted, known risks, and how to report a vulnerability |
| [Design system](DESIGN.md) | How the dashboard should look and behave |

## License

[MIT](LICENSE)
