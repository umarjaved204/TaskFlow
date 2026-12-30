# Security policy

## Report a vulnerability

Use [Report a vulnerability](https://github.com/umarjaved204/TaskFlow/security/advisories/new) on the repository's Security tab. Please do not open a public issue. Say what an attacker can do and how to repeat it.

This is a personal project, so there is no promised response time and no reward. Only the latest version of `main` gets fixes.

## What has been checked

The author of the code reviewed and attacked it in December 2026, on throwaway stacks. **This was not an independent audit.** What it found is fixed, apart from the risks below. CI checks the dependencies of the backend and the dashboard for known vulnerabilities.

## Who is trusted

- **Applications** are not trusted. One application must not see another one's data, or stop the others from using TaskFlow.
- **Handlers** are trusted code. A worker runs jobs of every application, unless you limit it to some queues.
- **The admin** sees and controls everything.
- **The machine** is trusted: anyone who can use Docker on it, or read `.env`, controls TaskFlow.

## Known risks

| Risk | What to do about it |
|---|---|
| **Workers can read and change the jobs of every application.** Their database role cannot reach API keys, admin sessions, sign-in counters, schedules or the audit log, and cannot run commands on the database server. It can still read every payload, and set any job's state and result. Limiting a worker to queues only decides which jobs it takes. | Run only handlers, and packages in them, that you trust with all of the data |
| **One application can still use a lot of disk.** This is only partly fixed. An application can have a limited number of unfinished jobs, and large requests use up its rate limit sooner. Finished jobs, results and attempts have no size limit until they are deleted, after 30 days by default. | [Watch the disk](docs/DEVELOPMENT.md#disk-space), or keep finished jobs for a shorter time |
| **Many cheap requests slow the API for everyone.** Requests with a wrong key or without one are not limited, because there is no application to count them for. | Limit requests for each address [in the proxy](docs/DEVELOPMENT.md#behind-https) |
| **Slow connections are not cut off.** A body has 30 seconds to arrive, but nothing limits how long the headers take, or how many connections one address opens. | Leave this to the proxy too. The [public setup](docs/DEVELOPMENT.md#public-server) limits the time, but not the number of connections |
| **Other programs on the same host name can get the admin's cookie.** Browsers do not separate cookies by port. If you are signed in at `127.0.0.1:8000` and open a malicious page from another port of `127.0.0.1`, that program can act as the admin. | Give TaskFlow a host name of its own. On `localhost`, sign out when you are done |
| **Without Redis there is no rate limit.** Jobs are still accepted then. | Limit requests in the proxy |
| **Strangers can block sign-in for up to 15 minutes** if TaskFlow does not know its proxy, because all visitors then share five attempts. Open sessions keep working. | [Set the trusted proxy](docs/DEVELOPMENT.md#behind-https) |
| **The images contain system packages with known vulnerabilities** that their makers have not fixed yet. | [Get new base images](docs/OPERATIONS.md#upgrading) at every upgrade |

## A public demo

With `TASKFLOW_DEMO=true`, anyone can look around without a password. It is off by default. [DEPLOY.md](docs/DEPLOY.md) puts such a demo on a server.

**What strangers can do**

- Read every application, queue, schedule, worker and job, with payloads, results and errors. So never run a real application there.
- Nothing else. The API refuses every change, the audit log and the list of API keys. A new admin route is closed to them until somebody opens it.
- Reach the dashboard and its admin API, and no other address. Caddy answers `404` for `/api/v1`, `/docs`, `/openapi.json` and `/readyz`. Postgres, Redis and the API publish no ports.

**What remains a risk**

| Risk | What to do about it |
|---|---|
| **The sign-in page is public.** An address gets 5 attempts in 15 minutes, and all together 100. | Use a random password of at least 20 characters |
| **Strangers can block sign-in, or new demos, for up to 15 minutes.** It takes 20 addresses to use up the 100 sign-in attempts, and 10 for the 100 demos. Open sessions keep working. | Wait, or stay signed in |
| **Somebody can slow the demo or take it offline.** Requests without a session are not limited, nor is the number of connections. | Accept it. The sample data is not worth protecting |
| **Visitors who share an address share its limits,** for example in one office. | Accept it |
| **The machine now faces the internet.** | Open SSH only to your own address, and install updates |
| **Backups and `.env` hold the password hash and all other secrets.** | Keep the copies private |
