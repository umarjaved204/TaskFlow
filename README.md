# TaskFlow

A distributed background job processing platform: applications submit jobs over a REST API, and independent worker processes run them and store the results.

**Status: Stage 3 of 6 (reliability), in progress. Not safe for real work yet.** Jobs run, their results are stored, failed jobs are retried, jobs can be cancelled, and they come back after a worker crash or a Redis restart. Failed jobs can be listed and run again.

| Part | Technology |
|---|---|
| API | Python 3.12, FastAPI, SQLAlchemy 2, Alembic |
| Source of truth | PostgreSQL 18 |
| Dispatch index | Redis 8 |
| Dashboard | React, TypeScript, Vite, Tailwind CSS |

## Run it

You need Docker with Compose, and Node 24 for the dashboard.

1. Copy `.env.example` to `.env` and set both passwords, using only letters and digits.
2. Start the backend: `docker compose up --build --detach --wait`
3. Check it: open <http://127.0.0.1:8000/readyz>. API docs are at <http://127.0.0.1:8000/docs>.
4. Start the dashboard: `cd frontend`, `npm ci`, then `npm run dev`. It only shows the API's status so far.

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

To run more workers: `docker compose up --detach --scale worker=3`. To write your own tasks, see [Handlers](docs/DEVELOPMENT.md#handlers).

## API

Send the key as `Authorization: Bearer <key>`. An application sees only its own queues and jobs. Full schemas are at `/docs`.

| Request | What it does |
|---|---|
| `POST /api/v1/queues` | Create a queue: `name`, optional `default_timeout_seconds` (300) and [retry settings](docs/DEVELOPMENT.md#retries) |
| `GET /api/v1/queues` | List queues |
| `GET /api/v1/queues/{name}` | Get one queue |
| `POST /api/v1/jobs` | Submit a job: `queue`, `task`, optional `payload` (any JSON up to 256 KB), `timeout_seconds` (1 to 3600) and `max_retries` (0 to 20). With an `Idempotency-Key` header, sending it again is [safe](docs/DEVELOPMENT.md#idempotency-keys) |
| `GET /api/v1/jobs` | List jobs, newest first. Filter with `queue` and `status`; page with `limit` and `cursor` |
| `GET /api/v1/jobs/{id}` | Get one job, with its payload and its result or error |
| `GET /api/v1/jobs/{id}/attempts` | List each time a worker ran the job, and how it ended |
| `POST /api/v1/jobs/{id}/cancel` | [Cancel](docs/DEVELOPMENT.md#cancelling) a job. `200` if it is cancelled, `202` if it is running and will be stopped |
| `POST /api/v1/jobs/{id}/retry` | [Run a failed job again](docs/DEVELOPMENT.md#failed-jobs), with all of its retries |

A job is `pending`, `queued`, `running`, `retrying`, `completed`, `failed` or `cancelled`. Errors share [one format](docs/DEVELOPMENT.md#errors).

See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for tests, migrations and configuration.
