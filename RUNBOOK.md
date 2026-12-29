# AgentForge runbook

## What healthy looks like

- `GET /health` returns `200` even when dependencies are down. It only proves the API process is up.
- `GET /ready` returns `200` when PostgreSQL and Redis both answer. `503` means a dependency is unavailable.
- The worker logs `agentforge worker started` and refreshes `agentforge:worker:<id>` in Redis.
- A new task moves `pending` or `queued` to `running`, then to a terminal status. The terminal row, steps, and any stored records are in PostgreSQL.

## Where to look

```bash
docker compose ps
docker compose logs api --tail 100
docker compose logs worker --tail 100
docker compose logs postgres --tail 50
docker compose logs redis --tail 50
```

API and worker logs are JSON on stdout: `ts`, `level`, `logger`, `message`. Uvicorn and Alembic startup messages are plain text.

Prometheus scrapes `api:8000/metrics` and `worker:9100/metrics`. Grafana is at port 3001, folder **AgentForge**.

## Task stuck in queued

1. Confirm the worker container is running and can reach Redis and PostgreSQL.
2. Check `agentforge_queue_depth` and `LLEN agentforge:queue` in Redis.
3. The worker promotes due retries from the `agentforge:delayed` sorted set and, every 5 seconds, looks for `pending` / `queued` rows that are missing from Redis. All workers share that check, through the key `agentforge:reconcile`. A crashed worker should be restarted with `docker compose restart worker`; the next loop requeues expired leases.
4. If Redis lost the queue entry but the row is still `queued`, the reconciler pushes it again. Duplicate queue entries are safe: the claim update allows only one worker to own the row, and it never takes a `running` task. Only lease recovery does that, so every lost run uses an attempt.

## Task stuck in running

The worker holds a lease for the agent's timeout. If the process dies, `lease_expires_at` passes and another loop sets the task back to `queued` and counts one attempt. If no retries are left, the task is dead-lettered instead, so a task that always crashes or stalls its worker cannot loop forever. If the same worker is alive but wedged, restart it. The old claim token will no longer match, so the stale execution stops instead of overwriting the new one.

## Task failed immediately

Open the execution in the dashboard or `GET /api/v1/tasks/{id}`.

- `Address is not allowed` or `Host is not allowed`: the HTTP tool blocked a private, loopback, link-local, or metadata target. Use a public `http` or `https` URL.
- `Tool '...' is not allowed`: the model selected a tool the agent does not have, or a tool outside the allowlist.
- `LLM API key is not configured`: the agent provider is `openai` and `LLM_API_KEY` is empty. Use `mock` for local runs.
- `Simulated transient LLM failure`: the task input set `simulate_transient_failures`. That hook is ignored when `ENVIRONMENT=production`.

Retries use exponential backoff from `RETRY_BASE_SECONDS` up to `RETRY_MAX_SECONDS`. When `attempt` exceeds `max_retries`, the task is marked `failed`, `dead_letter=true`, and a row is added to `dead_letters`. `POST /api/v1/tasks/{id}/retry` clears that state and queues the same task again.

- `LLM provider rejected the request (400)`: the provider did not accept the request. Check the model name and that the model supports tools.

## Load and crash tests

These use their own Compose project, `agentforge-loadtest`, with its own volumes and ports. They delete all data in that project and nothing else.

```bash
docker compose -f docker-compose.loadtest.yml up -d --build --scale worker=0
python scripts/task_checker.py --self-test
python scripts/load_test.py --label mine
python scripts/crash_test.py --label mine
docker compose -f docker-compose.loadtest.yml down -v
```

Run the scripts with the backend's Python environment. The full load test takes about 30 minutes, and the crash test about 6. `MOCK_LLM_DELAY_SECONDS` slows the mock model for these tests. Production refuses to start if it is set.

## Duplicate work

Creating a task with the same owner and idempotency key returns the existing row and sets `Idempotency-Replayed: true`. The database unique constraint is the source of truth. A second queue copy of the same task id does not run the tools twice, because the claim is conditional on status. A retried or recovered task does run its tools again from the first step. A repeated `store_record` call with the same data returns the record already saved, but an `http_request` POST is sent again.

## Authentication failures

- `401` on login: email or password does not match, or the user is inactive.
- `401` on other routes: the access token is missing, expired, or is a refresh token.
- Refresh tokens are one-time, and a password change revokes all of them. If a refresh fails, sign in again.
- `429` includes `Retry-After: 60`. Task creation has a tighter limit than general API calls.

## Production stack

Add `--env-file .env.production -f docker-compose.prod.yml` to the `docker compose` commands here. Grafana and the databases have no published ports. See [Deploy](README.md#deploy).

- Caddy fails with `port is already allocated` or `address already in use`: another program has port 80 or 443. Stop it, then recreate Caddy with `up -d --force-recreate caddy`. A plain `up -d` can start it without a network.
- `403 llm_not_allowed`: the `openai` provider is off, or the model is not in `LLM_ALLOWED_MODELS`.
- `403 demo_restricted`: the shared demo account tried something it may not do.
- `403 demo_off`: `DEMO_MODE` is off, or the demo account does not exist.
- `403 registration_closed`: `REGISTRATION_ENABLED` is off.
- `403 tool_disabled`: `HTTP_TOOL_ENABLED` is off.
- `429 daily_limit`: a daily task cap is used up. It resets at midnight UTC.

## Database or Redis is down

- Readiness goes `503`.
- When Redis is down, login, registration, and every signed-in route return `503`, because the rate limiter needs Redis. Token refresh and logout also return `503`. The dashboard keeps the session and offers a retry. Only `/health` and other public pages still answer.
- If Redis fails between the rate-limit check and the queue push, task creation returns `503` and the row stays `pending`. Retry the same idempotency key after Redis recovers, or wait for the worker to queue it.
- The worker waits during startup until the `users` table exists, so it can boot before the API finishes migrations and then retry.

## Migrations

The API container runs `alembic upgrade head` before serving traffic. To run it yourself from `backend` against a reachable database:

```bash
alembic upgrade head
python -m app.seed
```

Do not point `DATABASE_URL` at a production database from a laptop unless that is intentional. The migration creates users, agents, tasks, task steps, activity, stored records, and dead letters.

## Demo seed did not appear

`SEED_DEMO` must be true and `ENVIRONMENT` must not be `production`. Default demo passwords are refused in production. Seed is idempotent: it will not create a second demo task with the key `seed-demo-urgent-login`.

## SSE looks frozen

The event stream polls PostgreSQL and Redis and closes after a terminal status or about 120 seconds. The execution page reconnects until the task finishes. If the connection fails, it shows the error and loads the task once with a direct `GET`. Confirm the response is not being buffered by a proxy. The Compose nginx config sets `proxy_buffering off` and `X-Accel-Buffering: no`.

## Reset local data

```bash
docker compose down -v
docker compose up --build
```

`-v` deletes the Postgres volume, including users, agents, and execution history.
