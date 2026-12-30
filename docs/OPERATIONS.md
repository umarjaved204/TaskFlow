# Operations

How to run TaskFlow: back it up, upgrade it, make it handle more, and find out what is wrong. All settings are in [DEVELOPMENT.md](DEVELOPMENT.md#configuration).

Run the commands from the repository's folder in a POSIX shell. **On Windows, use Git Bash.** Windows PowerShell 5.1 damages backups made with `>`.

For a public server, [DEPLOY.md](DEPLOY.md) goes from an empty machine to a running demo.

## Everyday commands

| To | Run |
|---|---|
| Start, or apply a changed `.env` | `docker compose up --detach --wait` |
| Stop, and keep all data | `docker compose stop` |
| See what runs | `docker compose ps` |
| Read the last hour of a log | `docker compose logs --since 1h worker` |
| Check Postgres and Redis | `curl http://127.0.0.1:8000/readyz` |

**`docker compose down --volumes` deletes all data.**

A worker that stops lets its jobs finish first, for up to 5½ minutes. After that they go back to the queue.

## Backups

TaskFlow doesn't back itself up. Two things need a copy, kept on another machine:

- **The database**, which contains every payload and result, so protect the file.
- **`.env`**, or a new machine has other passwords and no admin sign-in.

Redis needs none, because it is rebuilt from Postgres.

```sh
docker compose exec -T postgres pg_dump -U taskflow -Fc taskflow > ../taskflow.dump
```

This works while TaskFlow runs, and the copy is of one moment. Run it regularly, for example every night with `cron`, under a new file name each time. Then [try a restore](#restoring) now and then: a backup nobody has restored is only a hope.

### Restoring

**This replaces all data in the stack you run it in.** It works in a new stack and in one that is in use. Use the version of TaskFlow that made the backup, or a newer one.

1. Stop everything that uses the database. Redis is emptied by this too, so no old job IDs stay behind.

   ```sh
   docker compose stop api scheduler worker redis
   ```

2. Start Postgres if needed, and create the database roles:

   ```sh
   docker compose run --rm roles
   ```

3. Replace the database:

   ```sh
   docker compose exec postgres dropdb -U taskflow --if-exists --force taskflow --maintenance-db=postgres
   docker compose exec postgres createdb -U taskflow --maintenance-db=postgres taskflow
   docker compose exec -T postgres pg_restore -U taskflow -d taskflow --exit-on-error < ../taskflow.dump
   ```

4. Start TaskFlow:

   ```sh
   docker compose up --detach --wait
   ```

What to expect afterwards:

- **Jobs carry on from the moment of the backup.** Those that were waiting run. Those that finished after the backup **run again**, because the backup doesn't know that they did.
- Jobs that were running count as lost by their worker, and are retried.
- Everything created after the backup is gone: jobs, keys, queues and changes to them.
- API keys work as before. Admin sign-in depends on `.env`.
- A schedule that came due since the backup fires once.

To keep jobs from starting before you have looked around, start only `docker compose up --detach --wait api`, and the rest later. Set `TASKFLOW_ADMIN_PASSWORD_HASH` first if you need the dashboard.

## Upgrading

1. Read the notes below for versions newer than yours. This shows yours:

   ```sh
   docker compose exec postgres psql -U taskflow -c 'SELECT version_num FROM alembic_version'
   ```

2. Stop everything that uses the database, and [back it up](#backups):

   ```sh
   docker compose stop api scheduler worker
   ```

3. Get the new version of the code, for example with `git pull`.
4. Get the newest base images, which have the latest security fixes, and start:

   ```sh
   docker compose pull postgres redis roles
   docker compose build --pull
   docker compose up --detach --wait
   ```

To go back, use the old code again and [restore](#restoring) the backup from step 2.

A new major version of Postgres can't read the old files. Never change `postgres:18-alpine` to another number without moving the data by backup and restore.

### Going back to before 0032

**Older versions would let a demo visitor act as the admin**, because they don't know that a session can be read-only. Delete those sessions before any older code starts. If you never set `TASKFLOW_DEMO`, there are none, but the steps are the same.

1. While you still have the new code, stop everything that uses the database, and [back it up](#backups):

   ```sh
   docker compose stop api scheduler worker
   ```

2. Delete the demo sessions:

   ```sh
   docker compose exec postgres psql -U taskflow -c 'DELETE FROM admin_sessions WHERE read_only'
   ```

3. Undo the migration. This deletes them too, should step 2 have been skipped:

   ```sh
   docker compose run --rm migrate alembic downgrade 0031
   ```

4. Get the older code, then build and start it:

   ```sh
   docker compose up --build --detach --wait
   ```

Older code can't start on a database that is still at `0032`: its own migration step stops with `Can't locate revision`. A backup made at `0032` needs the same steps after you restore it.

### From before 0031

This version gives each part of TaskFlow a [database role](DEVELOPMENT.md#database-roles) of its own.

- Before you start, add `POSTGRES_OWNER_PASSWORD`, `POSTGRES_APP_PASSWORD` and `POSTGRES_WORKER_PASSWORD` to `.env`. All must be different, also from `POSTGRES_PASSWORD`. Until then, the new version refuses every `docker compose` command.
- Workers used to know the superuser's password. If you don't trust everything that ran in them, [change it](DEVELOPMENT.md#configuration).
- An application with more than 10,000 unfinished jobs can't submit any more until enough of them have ended. To allow more, set `TASKFLOW_MAX_UNFINISHED_JOBS_PER_APPLICATION` first.

### From before 0027

- **Soon after the upgrade, jobs that finished more than 30 days ago are deleted.** To keep more, set `TASKFLOW_JOB_RETENTION_DAYS` in `.env` first. Undoing the migration doesn't bring them back. Only the backup does.
- The migration takes about a minute for each million finished jobs, and needs free disk space for a second copy of the `jobs` table.
- Don't leave an old worker running. It can't finish a job after the migration.

## Handling more

Look at the dashboard first. **Overview** shows how many slots are busy, and **Analytics** how long jobs wait.

| What you see | What to do |
|---|---|
| All slots are busy and jobs wait | Add workers: `docker compose up --detach --scale worker=4`. Name the number at every `up`, or it goes back to one |
| Slots are free, but one queue with very many short jobs is behind | [Split the queue](LOAD_TEST.md#how-to-go-faster) |
| One kind of job holds up all others | [Limit its queue](DEVELOPMENT.md#concurrency-limits), or [keep a worker free](DEVELOPMENT.md#limiting-a-worker-to-queues) for the others |
| Clients get `429` | Let them ask less often, or raise the [rate limit](DEVELOPMENT.md#rate-limit) |
| The machine's CPU is full | Use a larger machine, or lower the number of workers |

**Database connections set an upper limit.** Postgres accepts 100. The API can use 21, the scheduler 4, and each worker 6 with its 4 slots (slots plus two). So with one API and one scheduler, about 12 workers fit. For more, raise the limit in a `docker-compose.override.yml`:

```yaml
services:
  postgres:
    command: ["postgres", "-c", "log_error_verbosity=terse", "-c", "max_connections=200"]
```

## When something is wrong

| What you see | Likely reason | What to do |
|---|---|---|
| `/readyz` answers `503`, or nothing works | Postgres is down | `docker compose ps`, then `docker compose logs postgres`. Is the [disk full](#the-disk-is-full)? |
| `/readyz` says `degraded` | Redis is down | `docker compose up --detach redis`. Jobs were accepted meanwhile, and start by themselves |
| Jobs stay `pending` or `queued` | The queue is paused or full, its application is disabled, or no worker serves it | Look at Queues, Applications and Workers in the dashboard |
| Jobs stay `scheduled` or `retrying` after their time | No scheduler is running | `docker compose logs scheduler` |
| Jobs stay `running` after their worker died | The lease is still valid for up to 30 seconds, or no scheduler is running | Wait, then check the scheduler |
| `docker compose ps` shows a service as restarting | It can't start | Its log says why. In a worker, it is often a handler module that can't be imported |
| Jobs fail with `unknown_task` | The worker doesn't have that handler | Check `TASKFLOW_TASK_MODULES`, and restart the worker after changing a handler |
| Jobs fail with `process_died` | The handler crashed, or used too much memory | Look for the job's ID in the worker's log |
| Many `failed` jobs after an outage | They used up their retries | Fix the cause, then retry them on the Failed jobs screen |
| A submission gets `409` with `job_limit_reached` | The application has 10,000 unfinished jobs | Find out why they don't finish, or raise the [job limit](DEVELOPMENT.md#job-limit) |
| Sign-in answers `429` | Five wrong passwords, perhaps [somebody else's](DEVELOPMENT.md#admin-sign-in) | Wait up to 15 minutes |
| Sign-in answers `403` | This address isn't allowed | Add it to `TASKFLOW_DASHBOARD_ORIGINS` |
| Sign-in answers `503` | The password hash is missing or damaged | [Set it again](DEVELOPMENT.md#admin-sign-in) |

Every API answer has an `X-Request-ID`. Search the log for it to see what happened to one request, and for a job's ID to follow one job:

```sh
docker compose logs api worker | grep JOB_ID
```

### The disk is full

Postgres stops when it can't write. [These commands](DEVELOPMENT.md#disk-space) show how much is used, and by which application.

1. Make room outside TaskFlow first, for example with `docker image prune`.
2. Start Postgres again with `docker compose up --detach --wait`.
3. Keep finished jobs for a shorter time with [`TASKFLOW_JOB_RETENTION_DAYS`](DEVELOPMENT.md#deleting-old-records).

Deleting jobs makes room for new ones, but the files don't shrink. **Never delete files in the Postgres volume.**

### A password or key has leaked

| What | What to do |
|---|---|
| An API key | Create a new one, then revoke the old one, on the Applications screen or [on the command line](DEVELOPMENT.md#applications-and-api-keys) |
| The admin password | [Set a new hash](DEVELOPMENT.md#admin-sign-in). That ends every session. Then read the audit log |
| `REDIS_PASSWORD`, or one of the three role passwords | Change it in `.env`, then `docker compose up --detach --wait` |
| `POSTGRES_PASSWORD` | [Change it in Postgres](DEVELOPMENT.md#configuration), then in `.env` |
