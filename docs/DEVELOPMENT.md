# Development

How TaskFlow works inside, how to configure it and how to change it. For the overall design, read [ARCHITECTURE.md](ARCHITECTURE.md) first. To run it, see [OPERATIONS.md](OPERATIONS.md).

## Tools

- [uv](https://docs.astral.sh/uv/), which installs Python 3.12 for you. On Windows, avoid bare `py` or `python`: they may start another version.
- Node 24 with npm
- Docker with Compose

## Checks

CI runs the same commands.

| Folder | Command | What it does |
|---|---|---|
| `backend/` | `uv sync --locked` | Install dependencies |
| `backend/` | `uv run ruff check .` | Lint |
| `backend/` | `uv run ruff format --check .` | Check formatting |
| `backend/` | `uv run mypy` | Check types |
| `backend/` | `uv run pytest tests/unit` | Unit tests, no services needed |
| `backend/` | `uv run pytest` | Unit and integration tests; needs `docker compose up --build --detach --wait` first |
| `backend/` | `uv run pytest tests/e2e` | End-to-end tests of that running stack |
| `backend/` | `uv run pytest tests/public` | Tests of the [public server](#public-server) setup, on a stack of its own. Needs ports 80 and 443 to be free |
| `backend/` | `uv audit --locked` | Look for known vulnerabilities in the dependencies. uv still calls this command experimental |
| `frontend/` | `npm ci` | Install dependencies |
| `frontend/` | `npm run lint` | Lint |
| `frontend/` | `npm test` | Component tests |
| `frontend/` | `npm run build` | Check types and build |
| `frontend/` | `npm audit` | Look for known vulnerabilities in the dependencies |
| `frontend/` | `npm run test:browser` | Browser tests of the running stack. See [Dashboard](#dashboard) |

Integration tests drop and recreate their own database, `taskflow_test`. They never touch `taskflow`. In Redis they empty and use database 1; TaskFlow itself uses database 0.

They use the [database roles](#database-roles): the API's code signs in as the API does, and a worker's as a worker does. The fixture `engine` is the superuser, for preparing tests and looking at results.

In CI, the two checks for vulnerabilities have a job of their own. A new entry in a public list can make it fail without any change here.

[Load tests](#load-tests) start a stack of their own and are not part of CI, whose machines vary too much.

End-to-end tests use the stack's real database. They stop, kill and pause its workers, stop and restart Redis, restart the scheduler and run a second one. At the end, one worker and one scheduler are left running. Each run leaves behind one application named `e2e-...`. Do not run them against a stack that is doing other work.

## Load tests

`uv run python load/run.py`, from `backend/`, measures how fast TaskFlow is and prints the results as Markdown. It takes about ten minutes. To run only some of the measurements, name them: `submissions`, `throughput`, `waiting`, `limit` or `deletion`. The last published results are in [LOAD_TEST.md](LOAD_TEST.md).

With `--history 1000000`, the table already holds that many finished jobs, too young to be deleted. A million take a few minutes to create. `deletion` compares running jobs with and without old ones being deleted meanwhile.

- It starts a second stack, `taskflow-load`, with its own image, data, passwords and free ports, and removes it at the end. Only the image `taskflow-load` stays, so that the next start is quicker. The normal stack can keep running, but then shares the CPU. `.env` is not read.
- The API rate limit is off in that stack, and the [job limit](#job-limit) is too high to be reached.
- Every measurement runs three times. The results show the median, and the lowest and highest.
- A run fails if work is lost: every accepted submission must be stored, every job must complete at the first try, and a limited queue must reach its limit and never be seen above it. That is checked ten times a second, so a shorter breach could be missed. `deletion` also fails unless exactly the old jobs are gone at the end.
- It also shows how much CPU each service used and what database sessions waited for. Watching this did not slow the API down measurably.
- Results depend on what else the machine is doing. To compare two versions, close other programs and run them right after each other, more than once. For small differences, run both stacks at the same time and take turns in short bursts.
- The API is warmed up first, because its first requests after a start take several times longer.
- Building the image asks Docker Hub about its base images if they are not stored locally. If that fails, `docker pull` the ones named in `backend/Dockerfile`.
- Only one load test can run at a time. If one was killed, the next one prints the command that removes what it left.

## Configuration

Settings come from environment variables, then from `.env` in the repository root. Run backend commands from `backend/` so that file is found.

| Variable | Used by | Meaning |
|---|---|---|
| `POSTGRES_PASSWORD` | Compose | The superuser's password. Compose refuses to start unless this and the next four are set |
| `POSTGRES_OWNER_PASSWORD`, `POSTGRES_APP_PASSWORD`, `POSTGRES_WORKER_PASSWORD` | Compose | One for each of the [database roles](#database-roles). All four `POSTGRES` passwords must be different |
| `REDIS_PASSWORD` | Compose | The password of Redis |
| `TASKFLOW_DATABASE_URL` | Backend | Required |
| `TASKFLOW_REDIS_URL` | Backend | Required |
| `TASKFLOW_API_HOST`, `TASKFLOW_API_PORT` | API | Listening address; default `127.0.0.1:8000`, and all interfaces in the container |
| `TASKFLOW_API_THREADS` | API | Request threads per process, default 20. Each has a database connection, and the dispatcher has one more |
| `TASKFLOW_MAX_QUEUES_PER_APPLICATION` | API | Default 20. Lowering it removes nothing; it only stops new queues |
| `TASKFLOW_MAX_SCHEDULES_PER_APPLICATION` | API | Default 100. Lowering it removes nothing; it only stops new schedules |
| `TASKFLOW_MAX_UNFINISHED_JOBS_PER_APPLICATION` | API and scheduler | Default 10,000, or 0 for no limit. See [Job limit](#job-limit) |
| `TASKFLOW_RATE_LIMIT_PER_MINUTE` | API | Requests one application may send per minute, default 1200, or 0 for [no limit](#rate-limit) |
| `TASKFLOW_ADMIN_PASSWORD_HASH` | API | From `hash-password`. Without it, [admin sign-in](#admin-sign-in) is off |
| `TASKFLOW_DEMO` | API | `true` lets anyone look around [without a password](#demo-sessions). Default: off |
| `TASKFLOW_DOMAIN` | Compose | The name of a [public server](#public-server). Only `docker-compose.prod.yml` uses it, and requires it |
| `TASKFLOW_DEMO_KEY` | Compose | The API key for the sample jobs of a public server |
| `TASKFLOW_DASHBOARD_ORIGINS` | API | Where browsers open the dashboard, separated by commas. Default: ports 8000 and 5173 on `localhost` and `127.0.0.1` |
| `TASKFLOW_DASHBOARD_DIR` | API | The folder of the built dashboard. The image sets it. Without it, the API serves no dashboard |
| `TASKFLOW_TRUSTED_PROXIES` | API | Addresses of proxies whose `X-Forwarded-For` header to believe, separated by commas. Default: none |
| `TASKFLOW_JOB_RETENTION_DAYS` | Scheduler | How long to keep finished jobs, default 30. At least 7, or 0 to delete [no old records](#deleting-old-records) of any kind |
| `TASKFLOW_TASK_MODULES` | Worker | Required. The modules that contain handlers, separated by commas |
| `TASKFLOW_WORKER_SLOTS` | Worker | Jobs run at the same time per worker process, default 4. Each slot is a Python process of its own |
| `TASKFLOW_WORKER_QUEUES` | Worker | The only queues to serve, such as `shop/emails,shop/reports`. Default: every queue. See [Limiting a worker to queues](#limiting-a-worker-to-queues) |
| `TASKFLOW_SHUTDOWN_SECONDS` | Worker | How long a stopping worker lets its jobs run before it gives them back, default 330 |

The passwords of the three roles take effect at the next `docker compose up --detach`. The superuser's does not: Postgres stores it when the volume is first created. To change it, run this while Postgres is up, then put the same password in `.env`:

```sh
docker compose exec postgres psql -U taskflow -c '\password taskflow'
```

### Database roles

| Role | Used by | May |
|---|---|---|
| `taskflow` | The service `roles`, and you | Everything: it is the superuser |
| `taskflow_owner` | The service `migrate` | Change tables. It owns them |
| `taskflow_app` | API and scheduler | Read and write every row |
| `taskflow_worker` | Workers | Read applications, queues, jobs, attempts and workers. Record attempts and workers. Change only the columns that running a job needs |

- `backend/roles.sql` creates the roles and sets their passwords, each time the stack starts. The migrations grant the rights, from `0031` on.
- **A worker can still read and change the jobs of every application.** See [SECURITY.md](../SECURITY.md).
- Apart from Postgres itself, only `roles` gets the superuser's password. It runs `psql` from the Postgres image and none of our code.
- A migration that adds a table must grant rights on it, and one that lets a worker write another column must grant that. A test fails until each new table is decided on.
- To lock a row, Postgres asks for the right to update some column of it. That is why a worker may update `created_at` in `queues`.
- `TASKFLOW_DATABASE_URL` in `.env` signs in as the superuser. Only commands and tests on the host use it.

### Containers

The API, the scheduler and the workers run without root, without Linux capabilities and with at most 512 processes and threads in each container. They have no memory limit, because the right one depends on your handlers. To set one, add a `docker-compose.override.yml`:

```yaml
services:
  worker:
    mem_limit: 1g
```

If a handler goes over it, Linux kills a process in that container: either one child, whose job is then tried again, or the whole worker, which Compose restarts.

## Restarts

Compose starts a service again if it stops by itself, except the one-off migration. This matters most for the scheduler: without one, lost jobs, due retries and [delayed jobs](#delayed-jobs) wait.

- A container you stop yourself, with `docker compose stop` or `docker kill`, stays stopped.
- Services that were running come back when Docker itself restarts, for example after a reboot. To prevent that, use `docker compose stop` first.
- A service that cannot start, such as a worker with a broken handler module, is started again and again, with growing pauses. `docker compose ps` shows it as restarting, and its log shows why.
- Compose does not restart a process that hangs, only one that exits.

## Applications and API keys

Run these in the API container, or as `uv run python -m taskflow.admin ...` from `backend/`:

- Create an application: `docker compose exec api python -m taskflow.admin create-app shop`
- Create a key: `docker compose exec api python -m taskflow.admin create-key shop ci --expires-in-days 90`. The key is shown once. Leave out the option for a key that never expires.
- List keys: `docker compose exec api python -m taskflow.admin list-keys shop`
- Disable and enable an application: `docker compose exec api python -m taskflow.admin disable-app shop`, or `enable-app`. See [below](#disabling-an-application)
- Revoke a key, using the prefix from the list: `docker compose exec api python -m taskflow.admin revoke-key 0a1b2c3d4e5f`

Clients send the key as `Authorization: Bearer <key>`.

## Disabling an application

`disable-app` stops an application without losing anything. Repeating it is harmless.

- Once the command has returned, none of its jobs start and its keys are refused with `401`. Jobs that are already `running` carry on, and their results are stored.
- Its other jobs wait. Delayed jobs and retries still come due, but they too only wait.
- Its schedules create no jobs. One that was firing at that very moment may still create one, which then waits.
- `enable-app` lets everything carry on. Waiting jobs run in their old order, within about 7 s. A schedule that came due meanwhile fires once, however many runs it missed. Paused queues stay paused.
- Disabling locks the application and then all of its queues, so it waits for claims that have begun. A claim checks the application with its queue locked, in the statement after the lock: a check merged into the locking query could see the state from before the wait.
- Dispatch, workers and the scheduler also pass over disabled applications. That only saves work. The claim is what enforces it.

## Audit log

The `audit_log` table records who changed what: applications, API keys, queues and schedules, and jobs that were cancelled or retried. Submitting a job is not recorded, because the job is its own record.

- Signing in to the dashboard is recorded too, as `admin.sign_in` with the address it came from. Wrong passwords are not, or anyone could fill the table. The API's log shows those requests.
- `actor` is `cli` for the commands above, `api_key:<prefix>` for a request with a key and `admin` for the [admin API](#admin-api).
- `settings` holds what was sent to create or change a queue or schedule, never a payload. It shows new values, not old ones.
- `record(...)` in `taskflow/services/audit.py` adds the record in the transaction that makes the change, so there is never one without the other.
- A request that is refused, or that changes nothing, such as pausing a paused queue, leaves no record. A `PATCH` that sends a value the queue already has does leave one.
- Records from before migration `0024` have no `application_id` and no `settings`.
- Records are [deleted](#deleting-old-records) after a year.
- Any new route that changes something needs a record. A test compares the app's routes with a list and fails until the new one is added.

## Admin sign-in

One password opens the [dashboard](#dashboard). Sign-in is at `/api/admin/v1/session`: `POST` signs in, `GET` reads the session and `DELETE` signs out.

To turn it on:

1. Run `docker compose exec api python -m taskflow.admin hash-password` and type a password of at least 12 characters.
2. Put the line it prints in `.env`, as `TASKFLOW_ADMIN_PASSWORD_HASH=scrypt:...`.
3. Run `docker compose up --detach`.

- The parts of the hash are separated by `:`. The usual `$` would not work, because Compose reads it as a variable.
- If the hash is missing or damaged, only sign-in is off. It answers `503`, and client apps notice nothing.
- The session is a random token in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie. It lasts 12 hours. Postgres holds only a hash of it, so signing out really ends it. Setting a new password hash ends every session.
- `require_admin(...)` in `taskflow/api/admin/auth.py` protects every other admin route. It is attached in `create_app()`, to the router and not to each route. Requests that change something also need an allowed `Origin` and the session's `X-CSRF-Token`.
- API keys do not work on admin routes, and the cookie does not work on `/api/v1`.
- An address gets 5 attempts in 15 minutes, and all addresses together get 100. Then sign-in answers `429`. Attempts are counted in Postgres before the password is checked. If they cannot be counted, nobody can sign in. A success clears the count of its address.
- Known gap: through Docker's published port, all visitors seem to have one address. Five wrong passwords from anyone then block new sign-ins for up to 15 minutes. Open sessions keep working. The setup [behind HTTPS](#behind-https) closes this gap.
- One password is checked at a time, because each check takes 32 MB. A second one at that moment gets `429`.
- Hashes that begin with `scrypt:32768:8:1:` were made by an older version. They keep working, but guessing is three times as fast with them. Run `hash-password` again to get a stronger one, even for the same password.

### Demo sessions

With `TASKFLOW_DEMO=true`, `POST /api/admin/v1/session/demo` starts a session without a password, for a public demo. **Everyone can then read every application's jobs, with their payloads and results.** Never turn it on where a real application runs. It also needs the admin password to be set.

- **A demo can change nothing.** It may only do what has the mark `@demo_allowed` in `taskflow/api/admin/`. Every other admin route answers `403`, also a new one that nobody has thought about. `require_admin(...)` checks this.
- It cannot see the audit log or the list of API keys.
- The sign-in page asks `GET /api/admin/v1/session/demo` whether to offer the demo. In a demo, `useIsDemo()` hides what the API would refuse. Every table leaves out its `pinned` column by itself. Any other button that changes something must ask `useIsDemo()`.
- `test_demo.py` compares the marks with a list, and tries every admin route. To show visitors something new, add the mark and change the list.
- A demo lasts an hour. Turning the setting off ends all of them, and so does a new admin password.
- An address can start 10 in 15 minutes, and all addresses together 100. This is counted apart from sign-in attempts.
- All demos share the analytics, which are worked out again after 30 seconds, by one request at a time. With 7 days of a job every 2 seconds (450,000 attempts), a week took 2 seconds on one laptop. Without sharing, 10 such requests at once all timed out on two CPU cores.
- An address can send 600 requests a minute, of which 10 for analytics. As for the [other limit](#rate-limit), Redis counts them, and without Redis every request passes.
- Starting one is not in the audit log, or strangers could fill it.
- `backend/examples/demo_jobs.py` keeps the demo busy: a job every 2 seconds, which succeed, fail for good, or succeed at the third attempt. It is an ordinary client with an API key, creates its own queues and schedule, and waits while 20 jobs are waiting. The workers need the example tasks, as in Compose. From `backend/`:

  ```sh
  TASKFLOW_DEMO_KEY=paste-the-key-here uv run python examples/demo_jobs.py
  ```

- Older versions don't know that these sessions are read-only. See [going back](OPERATIONS.md#going-back-to-before-0032) before you run one.

### Behind HTTPS

Except for an address on the same machine, browsers refuse the session cookie over plain HTTP. Compose therefore publishes the API only on `127.0.0.1`. To open it to others, leave that as it is and run a proxy with a certificate on the same machine. Read the known risks in [SECURITY.md](../SECURITY.md) first.

1. Find the address that the proxy's requests come from. Through Docker's published port, that is the gateway of the Compose network:

   ```sh
   docker network inspect taskflow_default --format '{{(index .IPAM.Config 0).Gateway}}'
   ```

2. Put it in `.env`, with the address that browsers will open:

   ```sh
   TASKFLOW_DASHBOARD_ORIGINS=https://taskflow.example.com
   TASKFLOW_TRUSTED_PROXIES=172.18.0.1
   ```

3. Run `docker compose up --detach --wait`.
4. Start the proxy. [Caddy](https://caddyserver.com) gets a public certificate by itself if the name points to this machine and the internet can reach it. On a private network, add `--internal-certs`, and make each device trust Caddy's own root certificate:

   ```sh
   caddy reverse-proxy --from taskflow.example.com --to 127.0.0.1:8000 \
     --header-down "Strict-Transport-Security: max-age=31536000"
   ```

   The header makes browsers use only HTTPS for this name, for a year.

- An origin is the scheme, the name and any port other than 443, without a slash at the end. If it is not in the list, signing in answers `403`. The list replaces the default, so add `http://127.0.0.1:8000` to keep that address working too.
- `TASKFLOW_TRUSTED_PROXIES` makes the sign-in limit count each visitor and not the proxy. Without it, visitors still share one limit.
- The proxy must overwrite the `X-Forwarded-For` header that a client sends, as Caddy does, or add to its end. Programs on this machine can reach port 8000 directly and invent an address. Never use `*`, which believes the first address in the header, and that one is the client's.
- The gateway can change if the network is created again, for example after `docker compose down`. Check it if the limit seems to be shared again.
- The proxy opens all of the API, not only the dashboard: `/api/v1`, `/docs` and `/readyz` too.
- Requests without a valid key are not [limited](#rate-limit). If strangers can reach the proxy, let it limit the requests, the connections and the time for headers of each address. Caddy needs a plugin to limit requests.
- Give TaskFlow a host name of its own. Browsers send the admin's cookie to every port of the same name.

### Public server

`docker-compose.prod.yml` is added to the normal file on a server that anyone can reach. It puts Caddy in front, which gets the certificate, and starts two workers. [DEPLOY.md](DEPLOY.md) is the full guide. In `.env`:

```sh
COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
TASKFLOW_DOMAIN=taskflow.example.com
```

**Set `COMPOSE_FILE`, or a plain `docker compose up` goes back to the normal setup.** With it, all commands in these documents work as they are, except those that use port 8000.

- Only Caddy publishes ports: 80 and 443, on IPv4. Postgres, Redis and the API can only be reached from inside.
- **Clients can't use `/api/v1` from outside.** Under `/api`, Caddy passes on only `/api/admin/v1`, and it answers `404` for `/docs`, `/openapi.json` and `/readyz`. The rules are in `Caddyfile`.
- The file sets `TASKFLOW_DASHBOARD_ORIGINS` and `TASKFLOW_TRUSTED_PROXIES` itself, whatever `.env` says. Caddy has a fixed address in a network that only it and the API share, `172.30.80.0/24`.
- Each container keeps at most 50 MB of logs.
- For a [demo](#demo-sessions), set `TASKFLOW_DEMO=true`. For the sample jobs, also set `COMPOSE_PROFILES=demo`, and `TASKFLOW_DEMO_KEY` to a key of an application made for them.
- After a change to `Caddyfile`, run `docker compose restart caddy`. Compose doesn't notice it.

## Dashboard

The image builds `frontend/`, and the API serves it at `/`. [DESIGN.md](../DESIGN.md) says how it should look.

To work on it, start the stack, then run `npm ci` and `npm run dev` in `frontend/` and open <http://127.0.0.1:5173>. API requests are passed on to port 8000. To see a change on port 8000, build the image again.

- `taskflow/api/dashboard.py` answers only what no route matches, so the API keeps its own `404`s and `405`s. An unknown address opens the dashboard, which then shows that screen. Unknown addresses under `/api` and `/assets` stay `404`.
- Its content security policy allows only its own files, and no other site can show it in a frame. `/docs` has the same policy, except that Swagger UI may also set inline styles and use `data:` images.
- `/docs` is a second page of this build (`docs.html`), with the Swagger UI version from `package-lock.json`. FastAPI's own `/docs` and `/redoc` are off: they run scripts from a CDN, and any script on this address could act as a signed-in admin. An API without a built dashboard has no `/docs`, only `/openapi.json`. With `npm run dev`, the page is at `/docs.html`.
- All requests go through `request(...)` in `src/api.ts`. A `401` replaces the screen with the sign-in page and keeps the address, so signing in leads back to it.
- Every query is repeated every 2 s (the analytics every 30 s), but not while the tab is hidden. Show its data with `Loaded`, which covers loading, errors and data that is out of date.
- The filters and position of a paged list are in its address (`useView` in `Pager.tsx`). The API only pages towards older jobs, so the browser's history entry keeps the way back. A bookmarked page offers "Newest" instead of "Newer".
- `change(...)` changes a job, queue or schedule, then refreshes what is on the screen. The queue form sends only the fields that were edited.
- A running job with a `cancel_requested_at` is shown as "Stopping"; the API has no such state.
- Known gap: JavaScript rounds whole numbers above 2^53, so the job page shows such numbers in payloads and results slightly wrong. The API returns them exactly.
- The browser remembers the last application in `localStorage`. Nothing else is stored there.
- A new API key is kept only in the state of the page that created it, so it is gone once that page is left. Never put it in a query, or return it from a mutation: both are kept in memory for longer.

The browser tests need the stack's password, and Chromium from `npx playwright install chromium`:

```sh
TASKFLOW_ADMIN_PASSWORD=the-password npm run test:browser
```

`e2e/demo.spec.ts` also needs `TASKFLOW_DEMO=true` in the stack, and starts one of the 10 demos that an address gets in 15 minutes. `e2e/every-screen.spec.ts` follows the data of one application through all ten screens. The other files test the screens in detail. A new screen needs a place in both.

`TASKFLOW_URL` changes the address they use. Each run leaves behind a few applications named `browser-...`, and tries one wrong password. One test also starts a worker of its own with `docker compose run`, and kills it. For a stack with another name, set Compose's own variables, such as `COMPOSE_PROJECT_NAME`.

## Admin API

Routes under `/api/admin/v1`, for the dashboard. All of them need a [session](#admin-sign-in).

| Route | What it does |
|---|---|
| `/applications` | List and create applications |
| `/applications/{id}` | Get one. `POST` to `/disable` or `/enable` to [stop it or let it carry on](#disabling-an-application) |
| `/applications/{id}/keys` | List and create API keys. `POST` to `/{prefix}/revoke` to revoke one |
| `/applications/{id}/queues` | Read, change, pause and resume its queues. The list also counts the jobs that are `waiting` (`pending` or `queued`) and `running` |
| `/applications/{id}/jobs` | Read, cancel and retry its jobs |
| `/applications/{id}/schedules` | Read, pause, resume and delete its schedules |
| `/readiness` | The same as [`/readyz`](#health-endpoints), for the dashboard |
| `/overview` | [What is happening now](#activity), and how the last hour went |
| `/analytics` | [Runs, failures and times](#activity) of the last `hour`, `day` or `week`, by `period` |
| `/workers` | List the workers seen in the last 24 hours, with their [state, busy slots and running jobs](#worker-status) |
| `/audit` | List [audit records](#audit-log), optionally of one `application_id` |

- Queue, job and schedule routes run their `/api/v1` counterparts (`taskflow/api/admin/resources.py`), so both have the same rules and give the same answers, apart from the counts of the queue list. The admin cannot create queues, jobs or schedules.
- Only admin routes take the application from the address. In `/api/v1` it comes from the key and nothing else.
- A new key is in the answer that creates it and in no later one.
- Applications, keys, jobs, workers and audit records are paged with `limit` and `cursor`, newest first. Queues and schedules are not, because their number is capped.
- Every admin answer, also an error, has `Cache-Control: no-store`.

## Activity

`overview(...)` and `analytics(...)` in `taskflow/services/activity.py` work out the numbers on those two screens when they are read. There are no summary tables. They cover every application.

- They count attempts, not jobs. A job that needs three tries counts three times.
- The failure rate is failed ÷ (failed + completed). Released and cancelled attempts are in neither number, and their times do not count. Without any attempts there is no rate, which is not the same as 0%.
- Waiting time is `started_at - ready_at`, and running time is `finished_at - started_at`. An attempt starts once its claim has the queue's lock, so waiting for other claims is waiting time. In attempts from older versions it counts as running time. An attempt whose worker was lost runs until its lease was taken back.
- The buckets count back from now, so each covers the same length of time and the last one is never half empty. They do not start on the hour or at midnight.
- Workers and slots are those of workers that are `active` or `draining`.
- The overview never counts finished jobs, because that reads the whole table. `ix_jobs_unfinished` and `ix_job_attempts_finished_at` keep both queries quick, and a test checks that they are used.
- With a million finished jobs, the overview took about 15 ms, and the analytics about 25 ms for an hour, 110 ms for a day (33,000 attempts) and 600 ms for a week (230,000), on one development machine.
- The analytics give up after 5 s with a `503`. The dashboard asks for them every 30 s, not every 2.

## Logs

Every process logs one JSON object per line to stderr. To run the API on your machine instead of in Compose, use `uv run python -m taskflow.api` from `backend/`.

- `log_context(...)` in `taskflow.observability.logs` adds fields to every line logged inside its block.
- Each API response has an `X-Request-ID` header. Search the logs for that value to see everything the request logged.
- In a worker, every line about a job has `worker_id`, `job_id` and `attempt`, including what a handler logs through `logging`. Its `print` output does not. If a claim fails there is no `attempt` yet.
- A handler's traceback goes to the log only. It is neither stored nor returned by the API.
- Never log request headers, query strings, job payloads or API keys.
- When Postgres refuses a row, its error repeats the row. `connect_postgres(...)` keeps only the main message of such an error, and Compose starts Postgres with `log_error_verbosity=terse`, so that payloads stay out of both logs.

## Migrations

Compose applies migrations before the API starts. See [Upgrading](OPERATIONS.md#upgrading) for installations that are in use. To work on migrations, from `backend/`:

- Create: `uv run alembic revision --autogenerate -m "add queues"`, then review the file
- Apply: `uv run alembic upgrade head`
- Undo one: `uv run alembic downgrade -1`. This drops the data in whatever it removes.

A test runs every migration up, down and up again, and fails if the models and migrations differ.

## Job states

The allowed changes are listed once, in `taskflow/domain/states.py`. Every status change starts from `transition(...)` in `taskflow/engine/transitions.py`, which only updates jobs in an allowed state. If it changes no row, another process got there first.

`transition(...)` also sets `finished_at` when a job becomes `completed`, `failed` or `cancelled`, and clears it when a failed job is retried by hand. Postgres refuses a job whose state and finish time do not fit together, so a test that sets a state directly must set both.

A new state also needs a migration, because Postgres checks the list too.

## Idempotency keys

A client that gets no answer to a submission cannot tell whether the job was created. If it sent an `Idempotency-Key` header, it can send the same request again:

| Request | Answer |
|---|---|
| New key | `201` and the new job |
| Same key, same body | `200` and the original job, in its current state |
| Same key, different body | `422` with the code `idempotency_key_reused` |

- A key is 1 to 255 printable ASCII characters. Use a new random one, such as a UUID, for each job you want. Keys belong to an application, so two applications can use the same one.
- A key lasts as long as its job, even if the job failed. To run failed work again as a new job, use a new key.
- Once the job has been [deleted](#deleting-old-records), 30 days after it finished by default, the same key creates a new job.
- A request that was refused, for example because its queue does not exist, does not use up its key.
- Bodies are compared by a SHA-256 hash that ignores the order of object keys and leaves out fields at their default. A new optional field with a default therefore does not affect old keys, but changing an existing default would. `1` and `1.0` count as different.
- A unique index settles races. A request that meets another one with the same key waits until that one commits or rolls back. If the original job is being deleted at that moment, the request creates a new one.
- This prevents duplicate jobs, not duplicate runs: a job can still [run more than once](#handlers).

## Rate limit

An application can send 1,200 requests a minute to `/api/v1`. After that it gets `429` with the code `too_many_requests`, and `Retry-After` says how many seconds are left until the next minute. `TASKFLOW_RATE_LIMIT_PER_MINUTE` changes the number for all applications, and 0 turns the limit off.

- **Polling counts.** A client that asks for one job every second uses 60 of its 1,200 requests a minute. So do requests that are refused, for example with `422`.
- **Large requests count as several**, because reading them takes the API longer: one more for every full 16 KB of the body. A 256 KB payload counts as 17, and the largest body, 1 MB, as 65. A body sent in chunks, without a `Content-Length`, always counts as 65. No request counts for more than the whole limit.
- The API checks the key and counts the request before it reads the body. `KeyRoute` in `taskflow/api/auth.py` does this, and every `/api/v1` router needs it.
- All keys of an application share one count. Applications do not affect each other.
- A refused submission stores nothing and does not use up its idempotency key, so the client can send the same request again.
- The dashboard, its admin API and the health endpoints are not limited, apart from [demo sessions](#demo-sessions). Neither are requests with a wrong key: there is no application to count them for.
- Redis holds one counter for each application and minute (`taskflow/broker/rate_limit.py`). Where two minutes meet, a client can briefly send up to twice the limit.
- The limit protects the API from a client that sends too much. It is not a security control: **without Redis, every request passes.** If Redis hangs or stops, the requests of that moment wait a second or two for it, and then [none do](#dispatch) until it is back.

## Job limit

An application can have 10,000 unfinished jobs: all that are not `completed`, `failed` or `cancelled`, so also those that wait for their time. `TASKFLOW_MAX_UNFINISHED_JOBS_PER_APPLICATION` changes the number for all applications.

- **Submitting** one more is refused with `409` and the code `job_limit_reached`. Nothing is stored and the idempotency key is not used up, so the client can send it again later.
- **Sending a job again** with its idempotency key still returns the original job.
- **Schedules** skip a run while the application is at the limit. The scheduler logs `Skipped a run: the application has too many unfinished jobs`. The schedule carries on with its next time, and the run is not made up for.
- **Retrying** a failed job by hand always works, because it stores no new job.
- Submissions do not wait for each other, so several at the same moment can end up slightly over the limit.

### Disk space

The limit does not cover finished jobs, which stay [30 days](#deleting-old-records) with their payloads, results and attempts. A full disk stops every application, so watch it:

```sh
docker compose exec postgres sh -c 'df -h $PGDATA'
```

To find out which application uses the space:

```sh
docker compose exec postgres psql -U taskflow -c "SELECT a.name, count(*), pg_size_pretty(sum(pg_column_size(j.*))) AS size FROM jobs j JOIN applications a ON a.id = j.application_id GROUP BY a.name ORDER BY sum(pg_column_size(j.*)) DESC"
```

## Dispatch

A new job is `pending` until its ID is in Redis, in the sorted set `taskflow:ready:<queue ID>`, ordered by [score](#priorities). `dispatch_batch(...)` in `taskflow/engine/dispatch.py` moves jobs there, up to 500 from each queue at a time, with one transaction per queue: lock the queue if it has a [limit](#concurrency-limits), lock the best `pending` rows, push their IDs, mark them `queued`, commit.

- Keep the push before the mark. A crash in between only means the job is pushed again. The other way round, it could be `queued` without ever reaching Redis.
- The API dispatches from its own thread after each submission, so a submission never waits for its own push.
- When Redis fails, the API leaves it alone for 5 s at a time (`taskflow/broker/outage.py`). Dispatch and the [rate limit](#rate-limit) share this pause, so there is no failed push after every submission. Only the dispatcher tries again after a pause, and any request wakes it. A try can take seconds, so no request makes one.
- The scheduler sweeps every second for anything missed. Compose starts one; running several is safe.
- During an outage, the API and the scheduler each log `Dispatch failed` once. They log `Dispatch works again` the next time a dispatch succeeds. The API also logs `Redis failed` and `Redis is back`.
- The scheduler's tasks run in a `Loop` (`taskflow/engine/loop.py`). Each one fails on its own, so due jobs still become `pending` while Redis is down.

## Priorities

A job's `priority` is 0 to 9, and 0 by default. Within a queue, the job with the lowest score runs first: `score = ready_at - priority × 60 seconds`. So each level lets a job overtake jobs that have waited up to a minute longer.

- Low priorities cannot starve. A priority 9 job overtakes only the priority 0 jobs that became ready in the 9 minutes before it.
- In an older backlog, even priority 9 waits. Give urgent work a queue of its own.
- Priorities of different queues are not compared.
- Postgres calculates `score` as a column of `jobs`, so it follows every change to `ready_at` by itself. Never calculate it anywhere else.

## Delayed jobs

A job submitted with `run_at` does not start before that time. Until then it is `scheduled`.

```json
{"queue": "emails", "task": "hello", "run_at": "2027-01-31T09:00:00+01:00"}
```

- `run_at` must have a UTC offset, or `Z`, and can be up to 365 days ahead. Numbers are refused with `422`: `600` could mean a time in 1970 or "in ten minutes".
- The database clock decides when the time has come. The scheduler then makes the job `pending`, usually within about a second. It starts when a worker is free, so `run_at` is the earliest time, not a promise.
- A time in the past means now.
- `ready_at` is the job's `run_at`, so its waiting time and its [place in the queue](#priorities) count from there. For a time in the past, it is the time of submission, so an old date cannot jump the queue.
- With an [idempotency key](#idempotency-keys), the same moment written with another offset still matches.
- `run_at` cannot be changed. [Cancel](#cancelling) the job and submit a new one.
- Without a running scheduler, delayed jobs wait. They run once one is back.

## Recurring schedules

A schedule holds a cron expression, a timezone and the job to run. Each time it is due, the scheduler creates that job.

```json
{"name": "daily-report", "cron": "30 9 * * MON-FRI", "timezone": "Europe/Berlin", "queue": "emails", "task": "report"}
```

- The five fields are minute, hour, day of the month, month and weekday. There is no field for seconds, so a schedule runs once a minute at most. An expression that never comes due, such as `0 0 30 2 *`, is refused.
- If either the day of the month or the weekday starts with `*`, both must match. Otherwise one is enough: `0 0 1 * MON` runs on the 1st and on every Monday.
- `next_run(...)` in `taskflow/domain/cron.py` works out the times, with the library `cronsim`. `next_run_at` shows the next one.
- When the clocks go forward, a run at a fixed time that does not exist that day happens right after the gap. When they go back, a run in the repeated hour happens once. If the minute or hour field starts with `*`, as in `*/15 * * * *`, the schedule follows elapsed time instead.
- Known gap: where the clocks change by half an hour, which today is only Lord Howe Island, such an interval can miss one run on that day.
- **Overlap.** If a run is due while an earlier job of the schedule is unfinished, in any state including `retrying`, that run is skipped and logged. Set `overlap` to `allow` to run both. Retrying a failed job by hand can still overlap a later run.
- **Too many jobs.** At the [job limit](#job-limit), a run is skipped and logged as well.
- **Late runs.** After downtime a schedule fires once, however many runs it missed. That job's `scheduled_for` is the first time that was missed, and its `ready_at` is when it was created, so it cannot jump the queue.
- Jobs show the `schedule` that made them and the `scheduled_for` time. Handlers do not receive these.
- `fire_batch(...)` in `taskflow/engine/fire.py` looks for due schedules every second. One transaction creates the job and sets the next time. With several schedulers, the first one locks the schedule and the others skip it. A unique index on the schedule and `scheduled_for` is a second guard.
- A schedule that cannot fire does not hold up the others. The scheduler logs `Firing schedules failed` with its ID in the traceback, once per outage, and keeps trying.
- A paused schedule has no `next_run_at`. Resuming works out the next run from that moment, so missed runs are not made up. Repeating either is harmless.
- A schedule cannot be changed. Delete it and create it again. Its jobs stay, and those that wait still run, but their `schedule` becomes null.
- `timeout_seconds` and `max_retries` are null unless the schedule sets them. Its jobs then take the queue's settings at the time of each run.

## Changing a queue

`PATCH /api/v1/queues/{name}` changes the default timeout, the [concurrency limit](#concurrency-limits) and the [retry settings](#retries). Only the fields that are sent change. The name cannot change.

- Jobs copy their timeout and `max_retries` when they are submitted, so existing jobs keep theirs.
- Delays are read from the queue at each failure, so new ones apply from the next failure on. A job that is already `retrying` keeps its time.

## Concurrency limits

A queue's `concurrency_limit`, from 1 to 1000, is how many of its jobs can run at once, across all workers. `null`, the default, means no limit.

- **The claim enforces it.** With the queue locked, it counts the running jobs in its next statement. If the queue is full, the job is parked and the worker skips the queue for about a second, as for a [paused](#pausing-a-queue) one.
- **Dispatch avoids refusals.** It pushes at most `limit - running - queued` jobs. It takes the same lock, so two dispatchers cannot fill the same room.
- **When a job ends, its worker dispatches the next one.** If that fails, or the worker was lost, the scheduler's sweep does it within about a second.
- Lowering the limit stops nothing that is running, and nothing starts until there is room. Raising it dispatches more at once.
- Up to `limit` jobs are already in Redis, so a more urgent job that arrives later cannot overtake those.
- If a worker dies between popping an ID and claiming the job, that job holds a place until the [next repair](#rebuilding-redis), up to about 30 s. With a limit of 1, the queue stands still until then.
- The limit counts running jobs in Postgres. After a worker freezes, its old handler can overlap the new attempt for a moment.
- The count uses the index `ix_jobs_active`, so it does not get slower with the backlog of other queues.

## Pausing a queue

`POST /api/v1/queues/{name}/pause` sets `paused_at`, and `/resume` clears it. Repeating either is harmless.

- Once the pause request has returned, no job in the queue starts. Jobs that are already `running` carry on.
- Submissions are still accepted. They wait as `pending`, because dispatch passes over paused queues.
- IDs may already be in Redis. A worker that pops one parks the job: it is `pending` again, keeps its score, and no attempt is counted. `park(...)` in `taskflow/engine/transitions.py` does this.
- After a refusal, all slots of that worker process skip the queue for about a second. If every queue is skipped, the slot sleeps.
- Workers drop paused queues from their list when they next read it, within 5 s. For the same reason, a resumed queue can take about 7 s to start again.

## Rebuilding Redis

Redis keeps nothing on disk, and a worker can die just after it pops an ID. Either way a job is `queued` with no ID in Redis. `reconcile(...)` in `taskflow/engine/reconcile.py` repairs this: when the scheduler starts, and every 30 s after that, it pushes the ID of every `queued` job again.

- It does not look for gaps first. An ID that is already there stays as it is, with the same score.
- A job claimed at that moment can leave an outdated ID behind. A worker pops it, cannot claim the job, and moves on.
- If any IDs were missing, it logs `Put missing job IDs back in Redis` with their number. A small number now and then is normal: jobs that workers were just claiming.
- It runs in a thread of its own, so a long backlog does not hold up retries or recovery.

## Claiming

A worker slot (`taskflow/worker/slot.py`) pops an ID from Redis, then claims the job in Postgres with `claim(...)` in `taskflow/engine/claim.py`. An ID only means a job may be ready; the worker owns it only if the claim changes a row. One transaction locks the queue and checks that it is not [paused](#pausing-a-queue). One more statement then checks that the queue is not [full](#concurrency-limits) and its application not [disabled](#disabling-an-application), sets `running`, raises `attempt`, sets a 30 s lease and adds a row to `job_attempts`.

- The same ID can turn up twice. The second claim finds the job already `running` and changes nothing.
- Claims from one queue run one after another, because each locks the queue's row until it commits. A pause takes its turn among them. The lock is `FOR NO KEY UPDATE`: a plain `FOR UPDATE` would also block submissions.
- Those turns limit how fast one queue can start jobs, so do as little as possible while the queue is locked.
- Always lock the queue before the job. The other order could deadlock.
- A claim waits for the job's row lock. Never add `SKIP LOCKED`: during dispatch the ID may already have been popped while the row is still locked, and skipping it would lose the job's only ID.
- If Postgres fails during a claim, the ID goes back with its original score and the slot pauses for a second.
- Redis serves the first non-empty queue it is given, so each slot starts its list just after the queue it served last.
- Known gap: that rotation is per queue, not per application. An application with more queues gets a larger share of the workers.
- The Redis client used for popping needs a socket timeout longer than `POP_SECONDS`.

## Lost workers

When a lease expires, the scheduler takes the job back. `reap_batch(...)` in `taskflow/engine/reap.py` looks every second and ends the attempt as a failure with the error `lease_expired`, so the job is [retried](#retries) or fails.

- Every attempt ends in `end_attempt(...)` in `taskflow/engine/finish.py`, whoever ends it. It locks the job and requires it to be `running` with the same `attempt`. If a result and the reaper meet, the first one wins and the other changes nothing.
- The same check stops a worker that comes back late. It protects TaskFlow's records, not what the handler did elsewhere, so handlers must be safe to repeat.
- Each job is reaped in its own transaction. If one cannot be, the rest still are. This is slow for hundreds of jobs at once, so the reaper has a thread of its own and due retries do not wait for it.
- A job that crashes its whole worker also costs the jobs running beside it a failure each.
- The scheduler limits how long it waits for Postgres, as workers do. Nothing is recovered while no scheduler runs.

## Retries

A failed attempt is retried until the job has failed more than `max_retries` times. Then the job is `failed`, with the reason `retries_exhausted`. `finish(...)` decides this in one transaction, with the job's row locked.

| Queue setting | Default | Allowed |
|---|---|---|
| `max_retries` | 5 | 0 to 20. A job can set its own |
| `retry_initial_delay_seconds` | 5 | 1 to 3600 |
| `retry_multiplier` | 2 | 1 to 10 |
| `retry_max_delay_seconds` | 900 | 1 to 86400 |

- The longest wait is `initial delay × multiplier ^ (failures − 1)`, up to the maximum. The actual wait is random, between half of that and all of it, so jobs that failed together do not all come back together.
- Until then the job is `retrying`, and `ready_at` is when the retry is due. The scheduler then makes it `pending`, usually within a second.
- `ready_at` and the job's [priority](#priorities), which a retry keeps, decide its place in the queue. An attempt's waiting time is `started_at - ready_at`. Neither counts the backoff.
- `failure_count` is what uses up retries. `attempt` counts claims and never resets. A [retry by hand](#failed-jobs) sets `failure_count` back to 0.
- Timeouts, handler processes that die and unknown tasks are retried too. A newer worker may know the task.
- Two kinds of failure are final at once, with the reason `non_retryable`: a result that cannot be stored, and a `NonRetryableError` raised by the handler.

## Failed jobs

There is no separate dead-letter queue. `GET /api/v1/jobs?status=failed` lists the jobs that TaskFlow has given up on, newest first, each with its `failure_reason`. The index `ix_jobs_failed` keeps that quick however many completed jobs there are.

`POST /api/v1/jobs/{id}/retry` makes a failed job `pending` again. Fix the cause first, or it will most likely fail again.

- It gets all of its retries back. Attempt numbers carry on, and earlier attempts stay in its history.
- `ready_at` is the time of the request, so its waiting time and its place in the queue count from there.
- Until the next attempt starts, the job still shows the error of the last one.
- Only `failed` jobs can be retried. Any other state gets `409`, and so does the second of two requests at once. To run a cancelled job, submit it again.

## Cancelling

`POST /api/v1/jobs/{id}/cancel` depends on the job's state:

| State | Answer | What happens |
|---|---|---|
| `scheduled`, `pending`, `queued`, `retrying` | `200` | The job is `cancelled` at once and never runs |
| `running` | `202` | `cancel_requested_at` is set. The worker sees it at its next lease renewal and kills the handler, within about 11 s |
| `cancelled` | `200` | Nothing |
| `completed`, `failed` | `409` | Nothing |

- After a `202`, look at the job again to see how it ended. If the handler succeeds first, the job is `completed`.
- Any other ending becomes `cancelled`: an error, a timeout, a release at shutdown or a lost worker. `end_attempt(...)` decides this, so there are no exceptions. None of them counts as a failure, but the attempt keeps its error.
- If the worker is lost, the job is `cancelled` once its lease expires, within about 31 s.
- A cancelled job's ID may stay in Redis for a while. A worker that pops it cannot claim the job, and moves on.
- Cancelling does not undo what the handler already did, and does not stop programs it started.

## Workers

Compose starts one worker, with the handlers in `backend/examples`. It mounts that folder instead of building it into the image, so restart the worker after changing a handler. For more workers, use `docker compose up --detach --scale worker=3`.

To run one outside Compose, use `uv run python -m taskflow.worker` from `backend/`, with `TASKFLOW_TASK_MODULES` set, and with `TASKFLOW_DATABASE_URL` set to the role `taskflow_worker`: the URL in `.env` is the superuser's. Python must be able to import those modules.

- Unless it is [limited to some queues](#limiting-a-worker-to-queues), a worker serves every queue of every application that is neither [paused](#pausing-a-queue) nor [disabled](#disabling-an-application), and re-reads the list every 5 s.
- `finish(...)` in `taskflow/engine/finish.py` stores the result, or the error type and message and [whether to retry](#retries). It requires the job to be `running` with the same `attempt`, so a worker that has lost a job changes nothing.
- Error text is cut to a fixed length and cleaned of characters Postgres refuses, so recording a failure cannot fail itself.
- Leases last 30 s and are renewed every 10 s by a thread with its own database connection (`taskflow/worker/lease.py`), so busy slots cannot delay it.
- The slot itself stops a job 25 s after the last successful claim or renewal was **sent**, by the monotonic clock, or as soon as a renewal finds the job is no longer its own. This does not depend on the renewal thread or on Postgres.
- If Postgres is unreachable when a job ends, the slot retries until that deadline. Jobs survive an outage of about 10 s.
- On SIGTERM or Ctrl+C the worker takes no more jobs, lets running ones finish and exits with code 0. An ID popped meanwhile goes back to Redis.
- Jobs still running after `TASKFLOW_SHUTDOWN_SECONDS` are released: the handler is killed, the job is `pending` again, and the attempt ends as `released`. This does not count as a failure. The job waits from that moment, so `ready_at` is the time of the release.
- Compose kills the worker after 6 minutes. If your jobs may run for longer than 5 minutes, raise both `TASKFLOW_SHUTDOWN_SECONDS` and `stop_grace_period`, and keep the second at least 30 s higher. A job that never gets enough time starts again at every restart.
- Without Compose, start containers with `docker run --init`. Otherwise a stop signal in the first second or so, while Python is starting, is ignored.
- If a worker is killed or loses its lease, its job is [taken back](#lost-workers) once the lease expires.

### Limiting a worker to queues

`TASKFLOW_WORKER_QUEUES` keeps a worker free for certain queues, so that their jobs don't wait behind long ones from elsewhere. It holds the names of applications and queues, such as `shop/emails,shop/reports`. Without it, a worker serves every queue.

In Compose, the setting in `.env` limits every worker. To keep the normal worker and add a limited one, create `docker-compose.override.yml` next to `docker-compose.yml` and run `docker compose up --detach`:

```yaml
services:
  worker-emails:
    extends:
      file: docker-compose.yml
      service: worker
    environment:
      TASKFLOW_WORKER_QUEUES: shop/emails
```

- The limit is one-sided: the normal worker still serves `shop/emails` too.
- **A queue that no worker serves just waits**, without an error. This can happen once every worker is limited.
- A limited worker also skips paused queues and disabled applications.
- A queue that does not exist yet is logged once, and served within about 5 s of being created. So look for that line if a name may be misspelled.
- If the setting cannot be read, the worker logs why and does not start. Commas always separate queues, and there must be one slash in each. Applications created by older versions can have a comma or a slash in their name. They keep working, but cannot be named here. New ones cannot have such a name.
- The Workers screen shows the queues of each worker.

### Worker status

Each worker's row in `workers` holds its number of slots, the [queues it is limited to](#limiting-a-worker-to-queues), a sign of life (`last_seen_at`), and when it began and finished stopping. `list_workers(...)` in `taskflow/services/workers.py` works out the rest when it is read, by the database clock:

| State | Meaning |
|---|---|
| `active` | It reported in the last 30 s |
| `draining` | It was told to stop, and its running jobs may finish |
| `stopped` | It stopped normally |
| `dead` | Silent for more than 30 s, without having stopped |

- The thread that renews leases also reports every 10 s, with or without jobs. It reports after renewing, and a report that fails is only logged, so leases are still renewed.
- `dead` means silent, not certainly gone. A worker that was frozen or cut off is `active` again after its next report.
- Busy slots are the worker's running jobs whose latest attempt is its own and whose lease has not expired. A job it has lost is not counted. The admin API lists these jobs too.
- `list_workers(...)` leaves out workers that were last seen more than 24 hours ago. Those without attempts are [deleted](#deleting-old-records), and one that stopped normally can disappear sooner.
- If Postgres is unreachable at the very end of a shutdown, the worker shows as `dead` instead of `stopped`.
- Workers from before migration `0025` show as `dead` with 0 slots, even if they stopped normally.

## Handlers

A handler is a function registered under the task name that jobs are submitted with. It returns a JSON value of up to 256 KB.

```python
from taskflow.worker.tasks import task

@task("send_email")
def send_email(payload, job_id, attempt):
    return {"sent_to": payload["to"]}
```

If trying again cannot help, raise `NonRetryableError` from `taskflow.worker.tasks`, or a subclass of it. The job then fails without using its other retries:

```python
class NoSuchAccountError(NonRetryableError):
    pass
```

Any other exception is [retried](#retries), so make handlers [safe to run twice](#handlers-that-are-safe-to-run-twice).

Each slot has one child process (`taskflow/worker/child.py`) that imports the handler modules once and then runs one job after another.

- The slot asks for work only once its child is ready, so slow imports never use up a lease.
- The job's timeout counts from when the handler starts. After that the child is killed and replaced, because Python cannot stop a running function.
- An error in a handler, or a task nobody registered, leaves the child usable.
- The child checks each result before the job can complete. One that cannot be stored as JSON, such as a set, `NaN` or text with a NUL character, fails the job without a retry. Tuples become lists.
- `error_type` is the exception's class name, or one of `invalid_result`, `result_too_large`, `unknown_task`, `timeout`, `start_timeout` (the handler did not start within 10 s), `process_died` and `lease_expired` (the [worker was lost](#lost-workers)).
- If the worker is killed, its children stop too, even in the middle of a handler. The exception is a handler stuck in C code that never releases Python's global lock.
- Killing a child does not stop programs its handler started. Handlers cannot use `multiprocessing`; `subprocess` works.

### Handlers that are safe to run twice

A handler can run more than once for the same job: after an error, after a timeout, after a shutdown, and if its worker dies after the work is done but before the result is stored. After a freeze, two attempts can even overlap for a moment. TaskFlow ignores what the old attempt reports, but cannot undo what it did elsewhere. So make a second run harmless:

- **Use `job_id` as the key for outside effects.** It is the same for every attempt, while `attempt` changes. Many payment and email services accept such a key and ignore repeats.
- **In a database, write the effect and `job_id` in one transaction,** with a unique constraint on `job_id`. The second run finds the row and changes nothing.
- **Set values instead of changing them.** `balance = 50` can run twice; `balance = balance + 10` cannot.
- **Write files under a temporary name, then rename them,** so that a killed handler leaves no half-written file.

```python
@task("charge")
def charge(payload, job_id, attempt):
    # payments stands for your provider's client.
    return payments.charge(payload["amount"], idempotency_key=str(job_id))
```

A job that is [retried by hand](#failed-jobs) keeps its `job_id` too. A new submission gets a new one.

## Results

- `GET /api/v1/jobs/{id}` returns `result`, `error_type` and `error_message`. The result is null until the job completes. The error is from the latest attempt, so a job that is `retrying` has one too. A handler may also return null, so check `status` to see whether a job is done.
- `GET /api/v1/jobs/{id}/attempts` lists every attempt, oldest first, with its times, outcome, error and the wait before the next one.
- Jobs show `failure_count`, `max_retries` and, once failed, a `failure_reason`: `retries_exhausted` or `non_retryable`.
- The job list leaves out payloads, results and errors.

## Deleting old records

The scheduler deletes old records when it starts, and every hour after that (`taskflow/services/retention.py`). It has a thread of its own for this, so retries, recovery and dispatch do not wait.

| What | Deleted |
|---|---|
| Finished jobs, with their payload, result and attempts | `TASKFLOW_JOB_RETENTION_DAYS` after `finished_at`, 30 by default |
| Workers without attempts | Once they have stopped, or been silent for 24 hours |
| Admin sessions | Once they have expired |
| Sign-in counters | Once their 15 minutes are over |
| Audit records | After 365 days |

- With `TASKFLOW_JOB_RETENTION_DAYS=0`, none of this is deleted. Signing in still clears expired sessions and counters.
- `completed`, `failed` and `cancelled` jobs are treated alike. An unfinished job is never deleted, however old it is.
- Jobs go 1,000 at a time, the oldest first, each batch in a transaction of its own. Locked rows are passed over, so several schedulers do not wait for each other.
- If a retry by hand and the deletion meet, the first one wins: either the job runs, or the retry gets `404`.
- A worker with attempts stays until the last of them is deleted with its job.
- A worker that was only cut off for a day may have been deleted. It adds itself again, with the same ID, at its next heartbeat, within about 10 s. Until then its claims fail and the jobs go back to the queue.
- A deletion that fails is logged as `Deleting old jobs failed` and tried again an hour later. It does not stop the others.
- Postgres reuses the space of deleted rows, but does not give it back to the disk.

## Errors

Every API error has the same shape. `code` is for programs, `message` is for people, and `details` appears only for invalid requests.

```json
{"error": {"code": "validation_failed", "message": "The request is not valid.", "details": [{"field": "body.name", "message": "Field required"}]}}
```

Services raise `NotFoundError` (`404`) or `ConflictError` (`409`). Its `code` is `conflict` for a name that is taken and `queue_limit_reached`, `schedule_limit_reached` or [`job_limit_reached`](#job-limit) for one too many. An idempotency key sent with a different body is `422` with the code `idempotency_key_reused`. Too many requests are [`429`](#rate-limit). A body over 1 MB is `413`, or over 16 KB for the admin API, and one that takes longer than 30 s to arrive is `408`. An answer that comes before the end of the body closes the connection. Something that belongs to another application is "not found", so a caller can't learn that it exists. `/readyz` keeps its own body.

## Health endpoints

- `/healthz`: the process is alive.
- `/readyz`: `503` if Postgres is down. If only Redis is down it returns `200` with `degraded`, because submissions will still be accepted.

A proxy can block both from the internet. The dashboard reads `/api/admin/v1/readiness` instead. Without Postgres no session can be checked, so every admin route then answers `503`, and the overview shows Postgres as down and Redis as unknown.
