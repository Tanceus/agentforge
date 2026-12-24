# AgentForge

AgentForge is a small distributed control plane for running tenant-scoped AI agent tasks. A person submits work from a React dashboard. FastAPI authenticates the request, stores the task in PostgreSQL, and places the task id on a Redis queue. A worker claims it, calls either a local mock model or an OpenAI-compatible API, runs an allowlisted tool, and writes the result and step log back to PostgreSQL.

It is a portfolio project for backend, API, and GenAI-platform interviews. It is not a hosted product, and it has no production users.

## What it demonstrates

- Authenticated, tenant-isolated task APIs
- Durable execution state, retries, leases, and dead letters
- A mock model path that runs without a paid API key, plus an optional external LLM provider
- SSRF checks on user-controlled HTTP tool calls
- Prometheus metrics and a provisioned Grafana dashboard

## Features that work

- Register, log in, refresh, log out, update a profile, and change a password
- Create, edit, start, pause, and archive agents
- Queue a task, watch it over Server-Sent Events, cancel it, retry it, and read its steps
- Tools limited to `http_request`, `text_transform`, `branch`, and `store_record`
- Idempotency keys so a repeated create returns the original task
- Exponential backoff, then a dead-letter row when retries are exhausted
- Recovery of tasks whose worker lease expired. Each recovery uses one attempt, so a task that keeps crashing or stalling is dead-lettered
- Per-user dashboards, activity, stored records, and unresolved dead letters
- Admin aggregate counts that do not include another tenant's content
- `/health`, `/ready`, and `/metrics`

The mock provider does not call a model vendor. For the seeded Support Triage agent it trims the message, classifies urgency, branches to `priority` or `standard`, and stores a record. Set `LLM_PROVIDER=openai` and `LLM_API_KEY` only when you want the OpenAI-compatible client. That client is covered by a unit test with a fake HTTP transport. This repository's live demo uses the mock.

## Stack

| Piece | Role |
| --- | --- |
| FastAPI | HTTP API, validation, auth, SSE |
| PostgreSQL | Users, agents, tasks, steps, records, dead letters |
| Redis | Queue, delayed retries, rate limits, refresh-token ids, short dashboard cache, live events |
| Worker | Claims tasks, runs the model and tools, writes terminal state |
| React, TypeScript, Vite | Dashboard |
| Prometheus and Grafana | Scrape `/metrics` and show the provisioned dashboard |
| Docker Compose | Runs the services together |

PostgreSQL is the source of truth for completed work. Redis is coordination only.

```mermaid
flowchart LR
  UI[React dashboard] --> API[FastAPI]
  API --> Auth[Auth and validation]
  Auth --> Orch[Task orchestrator]
  Orch --> PG[(PostgreSQL)]
  Orch --> Redis[Redis queue]
  Redis --> Worker[Background worker]
  Worker --> LLM[Mock or OpenAI-compatible LLM]
  Worker --> Tools[Allowlisted tools]
  Worker --> PG
  API --> Prom[Prometheus]
  Prom --> Graf[Grafana]
```

## Repository structure

```text
backend/          FastAPI app, worker, Alembic migration, Pytest suite
frontend/         React dashboard
monitoring/       Prometheus scrape config and Grafana provisioning
scripts/          verify_http.py for a running API
docker-compose.yml
.env.example
README.md
RUNBOOK.md
PROJECT_STATUS.md
```

## Prerequisites

- Docker with Compose, for the full system
- Python 3.12 or 3.13, for backend tests without Compose
- Node.js 22, for the frontend

## Run with Docker Compose

From the repository root:

```bash
docker compose up --build
```

Compose supplies local defaults, including a development-only JWT secret. Copy `.env.example` to `.env` only when you want to override those defaults. Compose reads `.env` for variable substitution. `DATABASE_URL`, `REDIS_URL`, and `TRUST_PROXY` are fixed by Compose and cannot be overridden there. Do not put a real API key in a file you commit. `.env` is gitignored. `.env.example` contains placeholders and public demo values only.

The API container runs `alembic upgrade head` and, unless `SEED_DEMO=false`, seeds the demo accounts. There is no separate manual migration step for Compose.

| Surface | URL |
| --- | --- |
| Dashboard | http://localhost:8080 |
| API docs | http://localhost:8002/docs |
| Health | http://localhost:8002/health |
| Readiness | http://localhost:8002/ready |
| Prometheus | http://localhost:9091 |
| Grafana | http://localhost:3001 |

Grafana's local login is `admin` / `admin` unless `GRAFANA_ADMIN_PASSWORD` is set. The provisioned dashboard is in the AgentForge folder.

### Demo login

These accounts exist only when `SEED_DEMO=true` and `ENVIRONMENT` is not `production`. Production startup refuses the default demo password. They are public sample credentials, not personal accounts.

| Role | Email | Password |
| --- | --- | --- |
| Operator | `demo@example.com` | `DemoPass123!` |
| Admin | `admin@example.com` | `AdminPass123!` |

Open **Support Triage** and submit:

```text
Urgent: customer cannot log in to the billing portal
```

The seeded operator already has one completed run of that message.

## Run the tests without Docker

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
npm install
npm test
npm run build
npm run dev
```

`npm run dev` serves Vite on port 5173 and proxies `/api`, `/health`, `/ready`, and `/docs` to the Compose API at `http://localhost:8002`. To run the API outside Compose, start it on that port and first point `DATABASE_URL` and `REDIS_URL` at reachable services. The example URL uses the Compose hostname `postgres`, which resolves only on the Compose network.

To exercise a running API:

```bash
python scripts/verify_http.py
```

Set `AGENTFORGE_BASE_URL` if the API is not on `http://localhost:8002`.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `ENVIRONMENT` | `development`, `test`, or `production`. Any other value stops startup. Production rejects a weak `JWT_SECRET` and the default demo password. |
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
| `CORS_ORIGINS` | Comma-separated browser origins. |
| `RATE_LIMIT_PER_MINUTE` | Authenticated API limit per user. |
| `TASK_RATE_LIMIT_PER_MINUTE` | Task-create limit per user. |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | Login and registration limit. |
| `RETRY_BASE_SECONDS` | Base delay for exponential backoff. |
| `RETRY_MAX_SECONDS` | Cap for that delay. |
| `SEED_DEMO` | Seed the demo users, agent, and one completed task. |
| `DEMO_USER_EMAIL` / `DEMO_USER_PASSWORD` | Demo operator. |
| `ADMIN_USER_EMAIL` / `ADMIN_USER_PASSWORD` | Demo admin. |
| `TRUST_PROXY` | Use the last `X-Forwarded-For` entry, which the proxy adds, as the client IP. Compose sets this on the API because nginx is the proxy. |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | Postgres image settings. |
| `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` | Grafana local admin. |

## API

Interactive schemas are at `/docs`. Send `Authorization: Bearer <access_token>` on the routes below except health, readiness, metrics, register, and login.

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
| GET | `/health`, `/ready`, `/metrics` | Process, dependencies, Prometheus |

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

## Tests recorded for this tree

Run on 24 December 2026 on Windows with Python 3.13 and Node.js 22:

- Backend: every file in `backend/tests` — 78 passed. The files were split into three parallel pytest runs.
- Frontend: `npm test` — 11 passed. `npm run build` completed `tsc --noEmit` and the Vite production build.
- `docker compose config --quiet` exited 0.
- `docker compose up --build -d` built the images and started the full stack with PostgreSQL, Redis, and nginx. `python scripts/verify_http.py` exited 0.
- Against that stack, by hand: a task with an expired lease was recovered and completed, one with no retries left was dead-lettered, a 3 MB chunked body got 413, and logins through nginx with forged `X-Forwarded-For` values were still rate limited.

There is no screenshot in the repository. Use the dashboard after Compose is up.

## Security

- Passwords are bcrypt hashes. Access tokens are short-lived HS256 JWTs. Refresh token ids live in Redis and work once. Changing the password revokes all refresh tokens. Access tokens already issued stay valid until they expire.
- The browser stores tokens in `localStorage`, which is exposed to XSS. This is a demo choice, not a production session design.
- Users can access only their own agents, tasks, records, and dead letters. Missing resources return 404.
- The HTTP tool rejects non-HTTP schemes, credentials in URLs, localhost, private, link-local, shared (`100.64.0.0/10`), reserved, multicast, unspecified, and cloud-metadata addresses. DNS answers are checked, and each redirect is checked again. A public hostname still has a small DNS time-of-check/time-of-use window.
- The worker does not run shell commands or generated code. Tool arguments are schema-checked.
- Request bodies are limited to 1 MB, including chunked bodies. The HTTP tool stops reading a response at 200 KB. Login, registration, general API use, and task creation are rate limited.
- Compose sets `TRUST_PROXY=true` so nginx can pass the client IP. Do not expose the API port (8002) to untrusted clients with that flag on, because a client that skips nginx can spoof `X-Forwarded-For`.
- On 24 December 2026, `npm audit --omit=dev` reported two vulnerable packages, one high (`react-router`) and one moderate (`react-router-dom`). The fix is a major upgrade to React Router 7, which this app has not adopted. Five more findings, two of them critical, are in development dependencies and need major upgrades of Vitest and jsdom.
- No license file is included yet. See the note below.

Operational failures are described in [RUNBOOK.md](RUNBOOK.md). [PROJECT_STATUS.md](PROJECT_STATUS.md) records implementation scope and verification notes.

## Known limits

- One worker process type, not Celery and not a multi-region scheduler
- Mock decisions are deterministic rules, not a general model
- SSE closes after a terminal status or about 120 seconds. The dashboard reconnects until the task finishes
- Frontend automated tests cover formatting, the status badge, session refresh, and live task updates with a mocked API, not full browser flows
- Compose publishes Postgres (5434) and Redis (6381) on localhost only, for debugging. Redis has no password
- A task that is retried or recovered starts again from the first step, so its tools can run more than once

## License and contributions

This repository does not currently include a license. Until one is added, do not assume you may reuse the code. Issues and small pull requests are welcome once the repository is public. Please do not file secrets, production data, or vulnerability exploits as public issues.
