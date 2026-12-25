# TaskFlow

A distributed background job processing platform: applications submit jobs over a REST API, and independent workers run them with retries, leases and crash recovery.

**Status: Stage 1 of 6 (foundation).** The API serves health checks only. There is no job processing yet.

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
4. Start the dashboard: `cd frontend`, `npm ci`, then `npm run dev`.

See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for tests, migrations and configuration.
