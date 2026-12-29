# AgentForge

[![CI](https://github.com/Tanceus/agentforge/actions/workflows/ci.yml/badge.svg)](https://github.com/Tanceus/agentforge/actions/workflows/ci.yml)

AgentForge runs AI agent tasks in the background and keeps a record of every step.

![AgentForge dashboard with agent and task counts, task status, system checks, recent tasks, and activity](docs/screenshots/dashboard.png)

## Problem

An agent task can take a while, and it can fail partway: the model times out, a tool call fails, or the worker crashes. Running it inside a web request loses the work and leaves no record of what happened. Letting a model choose tools also needs limits on what it can reach.

AgentForge stores each task in PostgreSQL before it runs, passes it to a worker through Redis, and records each step. It handles:

- **Failures:** retries with exponential backoff, recovery when a worker's lease expires, and a dead-letter list when no attempts are left
- **Duplicate requests:** idempotency keys, so a repeated create returns the original task
- **Tool safety:** four allowlisted tools with checked arguments, and no shell commands or generated code
- **Separate users:** each user sees only their own agents, tasks, records, activity, and dead letters
- **Visibility:** live task status, step history, health checks, Prometheus metrics, and a Grafana dashboard

It is not a hosted product, and it has no production users.

## Screenshots

These are real screens from a local stack with the mock model and a made-up user.

| | |
| --- | --- |
| ![A running task with its first steps recorded](docs/screenshots/live-task.png)<br>A task while it runs | ![A completed task with its result and steps](docs/screenshots/completed-task.png)<br>The same task, completed |
| ![A task on attempt 1 whose steps start again after two steps](docs/screenshots/retry-after-crash.png)<br>Its worker was killed after step 2, so the task started again at step 3 | ![Two failed tasks marked as dead letters](docs/screenshots/dead-letters.png)<br>Tasks with no attempts left (failures simulated) |
| ![The form for an agent with its prompt, tools, retries, and model](docs/screenshots/agent-setup.png)<br>Agent setup | ![Recent tasks beside the activity log](docs/screenshots/activity-log.png)<br>Activity log, including the recovery after the crash |

## Load and crash results

Measured on 29 December 2026 with PostgreSQL and Redis in Docker, on one laptop: AMD Ryzen 9 5900HX (8 cores), 15.4 GB RAM, Windows 11, Docker 29.10 with 7.5 GB. The model was the mock with a 0.02 second delay, so these numbers show the cost of AgentForge itself, not of a real model. "Before" is the code before the fixes below.

**Load:** 1,000 tasks, sent as fast as the API accepted them (32 to 150 seconds), three runs for each row. Each cell shows the median run, then the lowest and highest.

| Workers | Version | Tasks per second | Wait, median | Wait, p95 | Most queue entries |
| --- | --- | --- | --- | --- | --- |
| 1 | before | 1.00 (0.93–1.25) | 529.6 (356.5–598.3) s | 869.9 (690.1–961.0) s | 15,393 (10,962–17,041) |
| 1 | after | 3.77 (3.69–4.37) | 109.8 (95.9–112.1) s | 205.5 (182.7–209.1) s | 839 (837–861) |
| 2 | before | 1.93 (1.20–1.96) | 234.9 (231.8–420.9) s | 416.8 (398.4–671.4) s | 6,665 (6,397–10,746) |
| 2 | after | 8.19 (6.83–8.26) | 44.2 (42.8–49.1) s | 80.1 (80.1–83.9) s | 702 (651–714) |
| 4 | before | 3.23 (2.45–7.12) | 83.6 (53.2–154.8) s | 192.5 (74.6–253.8) s | 2,749 (1,444–3,944) |
| 4 | after | 12.03 (11.74–12.63) | 11.9 (11.4–13.7) s | 20.2 (19.8–20.4) s | 279 (277–297) |

With the fix, throughput was about four times higher at every worker count. All 18,000 tasks completed, with no failed requests. [All measurements](docs/test-results) include total time and database load.

**Crashes:** 200 tasks and 4 workers. Each run killed a random worker in the middle of a task 10 times with `SIGKILL`, and killed Redis once, which emptied the queue.

| Version | Runs | Tasks completed | Confirmed kills | Lost, completed twice, or duplicate records |
| --- | --- | --- | --- | --- |
| before | 3 | 600 of 600 | 30 | 0 |
| after | 3 | 600 of 600 | 30 | 0 |

A script checks these rules in PostgreSQL after every run. To test the script itself, a lost task, a double completion, a duplicate record, and an uncounted attempt were planted on purpose. It [caught all of them](docs/test-results/checker/self-test.json).

**Real model:** 10 varied tasks on `gemini-3.5-flash-lite`, through Google's OpenAI-compatible API. The first full run completed 7 of 10. After the last fix below, 10 of 10 completed with the expected tools. All tests together used 43 requests.

### What the tests found

| Problem | Effect | Fix |
| --- | --- | --- |
| Every worker loaded every waiting task on each loop, and queued it again | The queue reached 17,041 entries for 1,000 tasks, and all workers slowed down | Workers share one check every 5 seconds, which skips tasks already in the queue |
| A leftover queue entry could restart a crashed task without counting an attempt | A task that keeps crashing its worker could have run more often than its limit | Only lease recovery can restart a running task |
| The client dropped the signature that Gemini adds to a tool call | Tasks failed with error 400 after their first tool | The call goes back to the model unchanged |
| The model was not told which values `text_transform` and `branch` accept | 3 of 10 real tasks failed on guessed values | The allowed values are now part of the tool description |

The second problem was noticed while checking a crash result, and a unit test shows it. It did not happen in the crash runs above. Each fix has a test that failed before it.

## Architecture

```mermaid
flowchart LR
  UI[React dashboard] --> Nginx[nginx]
  Nginx --> API[FastAPI]
  API --> Auth[Auth and validation]
  Auth --> Orch[Task orchestrator]
  Orch --> PG[(PostgreSQL)]
  Orch --> Redis[Redis queue]
  Redis --> Worker[Background worker]
  Worker --> LLM[Mock or OpenAI-compatible LLM]
  Worker --> Tools[Allowlisted tools]
  Worker --> PG
  API --> Prom[Prometheus]
  Worker --> Prom
  Prom --> Graf[Grafana]
```

1. The API authenticates the request, saves the task as `pending`, pushes its id to Redis, and marks it `queued`.
2. A worker claims the task with a conditional database update, so only one worker owns it at a time. The claim is a lease that lasts for the agent's timeout and is renewed before each step.
3. The worker asks the model for the next action, runs the chosen tool, and saves the step. It repeats this until the model gives a final answer. A task that needs more than 8 model calls fails.
4. A temporary failure schedules a retry. A permanent failure, or running out of attempts, moves the task to the dead-letter list.
5. The dashboard follows the task over Server-Sent Events.

PostgreSQL is the source of truth for tasks. Redis coordinates work and holds refresh-token ids, so signing in depends on it.

| Piece | Role |
| --- | --- |
| FastAPI | HTTP API, validation, auth, SSE |
| PostgreSQL | Users, agents, tasks, steps, records, dead letters |
| Redis | Queue, delayed retries, rate limits, refresh-token ids, short dashboard cache, live events |
| Worker | Claims tasks, runs the model and tools, writes terminal state |
| React, TypeScript, Vite | Dashboard, served by nginx, which also proxies the API |
| Prometheus and Grafana | Scrape the API and worker metrics and show the provisioned dashboard |
| Docker Compose | Runs the services together |

### Tools

| Tool | What it does |
| --- | --- |
| `http_request` | Sends a GET, POST, or HEAD request to a public address |
| `text_transform` | Applies a fixed text operation, such as trim, word count, or urgency classification |
| `branch` | Compares two values and returns one of two results |
| `store_record` | Saves a JSON record for the user |

### API

Interactive schemas are at `/docs`. Send `Authorization: Bearer <access_token>` on every route below except register, login, refresh, logout, health, readiness, and metrics.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/v1/auth/register` | Create a user and return tokens |
| POST | `/api/v1/auth/login` | Log in |
| POST | `/api/v1/auth/refresh` | Rotate a refresh token |
| POST | `/api/v1/auth/logout` | Revoke a refresh token |
| GET, PATCH | `/api/v1/auth/me` | Read or update the profile |
| POST | `/api/v1/auth/change-password` | Change the password |
| GET, POST | `/api/v1/agents` | List or create agents |
| GET, PATCH, DELETE | `/api/v1/agents/{id}` | Read, update, or archive |
| POST | `/api/v1/agents/{id}/start` | Start a draft or paused agent |
| POST | `/api/v1/agents/{id}/pause` | Pause an active agent |
| POST | `/api/v1/agents/{id}/tasks` | Queue a task. Optional `Idempotency-Key` header |
| GET | `/api/v1/tasks` | List tasks. Filters: `q`, `status`, `agent_id`, `dead_letter` |
| GET | `/api/v1/tasks/{id}` | Task plus steps |
| POST | `/api/v1/tasks/{id}/cancel` | Cancel a non-terminal task |
| POST | `/api/v1/tasks/{id}/retry` | Requeue a failed task |
| GET | `/api/v1/tasks/{id}/events` | Server-Sent Events |
| GET | `/api/v1/dashboard` | Counts, recent work, and dependency checks |
| GET | `/api/v1/activity` | Activity page |
| GET | `/api/v1/records` | Stored tool records |
| GET | `/api/v1/dead-letters` | Unresolved dead letters |
| GET | `/api/v1/admin/overview` | Admin counts only |
| GET | `/health`, `/ready`, `/metrics` | Process, dependencies, Prometheus. nginx does not serve `/metrics` |

Task statuses are `pending`, `queued`, `running`, `completed`, `failed`, and `cancelled`.

Example, after copying the access token from login:

```bash
curl -s http://localhost:8002/api/v1/auth/login \
  -H "content-type: application/json" \
  -d "{\"email\":\"demo@example.com\",\"password\":\"DemoPass123!\"}"
```

```bash
curl -s http://localhost:8002/api/v1/agents/$AGENT_ID/tasks \
  -H "authorization: Bearer $TOKEN" \
  -H "content-type: application/json" \
  -H "Idempotency-Key: demo-run-001" \
  -d "{\"input\":{\"text\":\"Urgent: customer cannot log in to the billing portal\"}}"
```

Repeating that key returns the same task and sets `Idempotency-Replayed: true`.

### Repository structure

```text
backend/             FastAPI app, worker, Alembic migration, Pytest suite
frontend/            React dashboard
monitoring/          Prometheus scrape config and Grafana provisioning
scripts/             Checks for a running stack, plus the load, crash, and real model tests
docs/                Screenshots and raw test results
.github/workflows/   CI
deploy/              Caddy configuration for production
docker-compose.yml
docker-compose.prod.yml
docker-compose.loadtest.yml    Separate stack for the load and crash tests
docker-compose.realmodel.yml   Separate stack for the real model test
.env.example
.env.production.example
RUNBOOK.md           Operations and troubleshooting
LICENSE
```

## Run

You need Docker with Compose. From the repository root:

```bash
docker compose up --build
```

The API container applies the database migration and, unless `SEED_DEMO=false`, creates the demo accounts.

| Surface | URL |
| --- | --- |
| Dashboard | http://localhost:8080 |
| API docs | http://localhost:8002/docs |
| Health | http://localhost:8002/health |
| Readiness | http://localhost:8002/ready |
| Prometheus | http://localhost:9091 |
| Grafana | http://localhost:3001 |

Grafana's local login is `admin` / `admin` unless `GRAFANA_ADMIN_PASSWORD` is set. Its first start can take a few minutes while it creates its database. The provisioned dashboard is in the AgentForge folder.

### Demo login

These accounts exist only when `SEED_DEMO=true` and `ENVIRONMENT` is not `production`. Production never creates them. It has its own restricted demo account, described under [Deploy](#deploy). They are public sample credentials, not personal accounts.

| Role | Email | Password |
| --- | --- | --- |
| Operator | `demo@example.com` | `DemoPass123!` |
| Admin | `admin@example.com` | `AdminPass123!` |

Open **Support Triage** and submit:

```text
Urgent: customer cannot log in to the billing portal
```

The mock provider trims the message, classifies urgency, branches to `priority` or `standard`, and stores a record. The seeded operator already has one completed run of that message.

### Use a real model

The default `mock` provider follows fixed rules and needs no API key. To use an OpenAI-compatible API, set `LLM_API_KEY` and `LLM_OPENAI_ENABLED=true`, list your model in `LLM_ALLOWED_MODELS`, and choose `openai` as the agent's provider, or set `LLM_PROVIDER=openai` for agents that do not choose one. The seeded agent always uses the mock.

### Configuration

Compose supplies local defaults, including a development-only JWT secret. To override them, copy `.env.example` to `.env`, which is gitignored. `DATABASE_URL`, `REDIS_URL`, and `TRUST_PROXY` are fixed by Compose and cannot be overridden there. Never commit a real API key.

| Variable | Purpose |
| --- | --- |
| `ENVIRONMENT` | `development`, `test`, or `production`. Any other value stops startup. Production rejects a weak `JWT_SECRET` and default database or demo passwords. |
| `LOG_LEVEL` | Python log level. Application logs are JSON on stdout. Uvicorn and Alembic write their own startup messages as plain text. |
| `DATABASE_URL` | SQLAlchemy URL. Compose uses PostgreSQL. |
| `REDIS_URL` | Queue, cache, rate limits, and refresh tokens. |
| `JWT_SECRET` | HMAC secret. Production requires at least 32 characters. Only the length and known defaults are checked, so generate it randomly. |
| `JWT_ALGORITHM` | Default `HS256`. |
| `ACCESS_TOKEN_MINUTES` | Access-token lifetime. Default 30. |
| `REFRESH_TOKEN_DAYS` | Refresh-token lifetime. Default 7. |
| `LLM_PROVIDER` | `mock` or `openai`. |
| `LLM_API_KEY` | Required only for `openai`. Leave empty for the mock. |
| `LLM_BASE_URL` | OpenAI-compatible base URL. |
| `LLM_MODEL` | Default model name when an agent does not set one. |
| `LLM_TIMEOUT_SECONDS` | Provider request timeout. |
| `LLM_OPENAI_ENABLED` | Allows the `openai` provider. Default `false`. |
| `LLM_ALLOWED_MODELS` | Comma-separated models that the `openai` provider may use. |
| `LLM_MAX_TOKENS` | Output limit for each model call, sent as `max_tokens`. Default 1000. |
| `CORS_ORIGINS` | Comma-separated browser origins. |
| `RATE_LIMIT_PER_MINUTE` | Authenticated API limit per user. |
| `TASK_RATE_LIMIT_PER_MINUTE` | Task-create limit per user. |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | Login and registration limit. |
| `DAILY_TASKS_PER_USER` / `DAILY_TASKS_TOTAL` | Tasks per UTC day, including manual retries. Defaults 100 and 500. 0 turns a cap off. |
| `RETRY_BASE_SECONDS` | Base delay for exponential backoff. |
| `RETRY_MAX_SECONDS` | Cap for that delay. |
| `REGISTRATION_ENABLED` | Lets visitors create accounts. Default `true`, but `false` in the production Compose file. |
| `HTTP_TOOL_ENABLED` | Lets agents use `http_request`. Default `true`, but `false` in the production Compose file. |
| `SEED_DEMO` | Seed the demo users, agent, and one completed task. |
| `DEMO_USER_EMAIL` / `DEMO_USER_PASSWORD` | Demo operator. |
| `DEMO_DAILY_TASKS_PER_VISITOR` | Demo tasks per visitor address and UTC day, including manual retries. Default 15. 0 turns it off. |
| `DEMO_RESET_HOURS` | Hours between resets of the production demo account. Default 6. 0 turns resets off. |
| `ADMIN_USER_EMAIL` / `ADMIN_USER_PASSWORD` | Demo admin. |
| `TRUST_PROXY` | Use the last `X-Forwarded-For` entry, which nginx sets, as the client IP. Compose sets this on the API because nginx is the proxy. |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | Postgres image settings. |
| `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` | Grafana local admin. |

## Deploy

`docker-compose.prod.yml` runs the whole stack on one server. Caddy gets the HTTPS certificate and is the only service with public ports (80 and 443).

1. Point a domain at the server with an `A` record. Do not add an `AAAA` record: Docker hides IPv6 visitors' addresses, so they would share one rate limit.
2. Copy `.env.production.example` to `.env.production` and fill it in. Create each secret with `openssl rand -hex 32`. Compose refuses to start if a required value is missing.
3. Start it:

```bash
docker compose --env-file .env.production -f docker-compose.prod.yml up -d --build
```

To try it on your own computer, set `SITE_ADDRESS=agentforge.localhost`. The browser will warn about Caddy's local certificate.

**Demo account:** `DEMO_MODE=true` creates one shared account, and no admin. It cannot change its password or profile, and its agents use only the mock provider. Setting `DEMO_MODE=false` and restarting the stack with the command above disables the account.

With demo mode on, the login page shows a "Try the demo" button. The server signs the visitor in, so the browser never receives the password.

The worker clears the demo account and restores its example agent and task every 6 hours. It waits for unfinished tasks first, and never touches other accounts. Change the interval with `DEMO_RESET_HOURS`, or set 0 to turn it off.

The dashboard hides the options below while they are off.

**Registration** is closed unless you set `REGISTRATION_ENABLED=true`. New accounts do not have the demo restrictions.

**`http_request`** is off unless you set `HTTP_TOOL_ENABLED=true`. When it is on, any account can send requests to public sites from your server.

**Grafana** has no public port. On the server, find its address, then open a tunnel from your computer and visit http://localhost:3001:

```bash
docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' agentforge-prod-grafana-1
ssh -L 3001:GRAFANA_ADDRESS:3000 you@your-server
```

The Postgres and Grafana passwords take effect only when their volumes are first created. Editing `.env.production` later does not change them.

**Check it** with demo mode on. This runs a task, tries the forbidden actions, and tests rate limits. With `--restart` it also restarts every container and confirms that the data survived. `--reset` also triggers the scheduled reset, which deletes the demo account's data, and adds a second test user that cannot sign in. Use it only on a test server:

```bash
python scripts/verify_prod.py --env-file .env.production --restart
```

## Tests

Backend tests use SQLite and fakeredis. They do not need Postgres, Redis, or an API key.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
.\.venv\Scripts\python -m pytest
```

```bash
cd backend
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest
```

Frontend, from `frontend/`:

```bash
npm ci
npm test
npm run build
npm run dev
```

`npm run dev` serves Vite on port 5173 and proxies `/api`, `/health`, `/ready`, and `/docs` to the Compose API at `http://localhost:8002`. To run the API outside Compose, start it on that port and first point `DATABASE_URL` and `REDIS_URL` at reachable services. The example URL uses the Compose hostname `postgres`, which resolves only on the Compose network.

To exercise a running Compose stack, including the demo login:

```bash
python scripts/verify_http.py
```

Set `AGENTFORGE_BASE_URL` if the API is not on `http://localhost:8002`.

The load and crash tests run on their own stack, with separate data. [RUNBOOK.md](RUNBOOK.md#load-and-crash-tests) has the commands. `scripts/real_model_test.py` needs `LLM_API_KEY` in `.env` and can cost money.

### Latest results

Run on 29 December 2026 on Windows with Python 3.13 and Node.js 22:

- Backend: 179 passed, split into four parallel pytest runs
- Frontend: 25 passed, and the production build completed
- `npm audit --omit=dev` reported no vulnerabilities

Run on 24 December 2026, before the fixes above:

- `python scripts/verify_http.py` exited 0 against the Compose stack with PostgreSQL, Redis, and nginx. It checks a full task run, an idempotent replay, the event stream, user isolation, and a blocked metadata address
- `python scripts/verify_prod.py --restart --reset` passed all 29 checks against the production stack, started from empty volumes at `agentforge.localhost`

CI runs the backend tests on Python 3.12 and 3.13, the frontend tests and build, and the Docker image builds. It also starts the production stack without a real domain and runs `scripts/verify_prod.py`.

## Trade-offs

- **Custom worker, not Celery:** the lease, retry, and recovery logic is visible and tested here, but this project has to maintain it.
- **PostgreSQL and Redis:** a task survives losing its queue entry, because workers requeue saved tasks. The cost is two services, and signed-in API routes return 503 when Redis is down, because the rate limiter needs it.
- **Retries start over:** a retried or recovered task runs again from its first step. This is simple, but tools can run more than once. `store_record` recognises a repeated call by its content and its place among identical calls, and a unique index stops a second copy.
- **Every lost lease uses an attempt:** a task that keeps crashing its worker cannot loop forever, but restarting a worker in the middle of a task also uses one.
- **Mock model by default:** the demo is free and repeatable, but it does not show how a real model behaves.
- **Tokens in `localStorage`:** this keeps the dashboard simple, but any cross-site scripting bug could read them. A production app should use a safer session design.
- **Server-Sent Events that check the database:** updates survive missed Redis messages, but each open task page checks the database about once a second.

### Security measures

- Passwords are bcrypt hashes. Access tokens are HS256 JWTs that last 30 minutes by default. Refresh tokens work once.
- Changing the password revokes all refresh tokens. Access tokens already issued stay valid until they expire.
- Another user's agents and tasks return 404. The admin overview returns counts only.
- The HTTP tool rejects non-HTTP schemes, credentials in URLs, and every address that is not public, including cloud metadata addresses. It checks DNS answers and each redirect, and stops reading a response at 200 KB.
- Request bodies are limited to 1 MB, including chunked bodies. Login, registration, signed-in API use, and task creation are rate limited.

## Limitations

- **Repeated tool calls:** a retry can send the same `http_request` POST twice. `store_record` saves a second record if a real model words the data differently on the retry.
- **DNS timing gap:** a public hostname could change its address between the SSRF check and the request.
- **Development setup:** `docker-compose.yml` is for local use only. It uses public default passwords, has no TLS, and runs Redis without a password. Postgres (5434) and Redis (6381) are published on localhost only, but the other ports are open to your network.
- **Direct API access:** the development Compose file trusts `X-Forwarded-For`, so a client that reaches port 8002 without nginx can fake its address. Do not expose that port to untrusted clients.
- **Model support:** only one live model has been tried, `gemini-3.5-flash-lite`, with 10 short tasks. If a model sends wrong tool arguments, the task fails and the model gets no chance to correct them.
- **Test coverage:** backend tests use SQLite and fakeredis. Frontend tests use a mocked API. In CI, only `verify_prod.py` covers the full stack.
- **Public demo:** demo visitors see and can change each other's data until the next reset. There are no automatic backups.
- **Performance:** the load tests used one laptop, which was also running other programs, and at most 4 workers. They measured a burst of short mock tasks, not steady traffic or a real model. A worker runs one task at a time.
- **Crash tests:** they kill workers and Redis, but not PostgreSQL or the API. Signed-in requests fail while Redis is down.
- **Live updates:** each event stream closes after about 120 seconds. The dashboard reconnects until the task finishes.
- **Development dependencies:** five `npm audit` findings remain, two of them critical. They need major upgrades of Vitest and jsdom and are not part of the production build.

For troubleshooting, see [RUNBOOK.md](RUNBOOK.md).

## License

[MIT](LICENSE)
