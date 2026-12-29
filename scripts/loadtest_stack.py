"""Shared helpers for load_test.py, crash_test.py and task_checker.py.

Everything here works only on the isolated stack in docker-compose.loadtest.yml. reset() deletes all
data, so it first confirms the database name, which no other stack in this repository uses.
"""

import json
import os
import platform
import re
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psycopg
import redis

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "agentforge-loadtest"
DATABASE = "agentforge_loadtest"
API = "http://127.0.0.1:18002"
POSTGRES = f"postgresql://loadtest:loadtest-only@127.0.0.1:15434/{DATABASE}"
QUEUE = "agentforge:queue"
FINAL = ("completed", "failed", "cancelled")

# Test-only history. The app keeps just the current status, which cannot show a task finishing twice.
# `worker` is the address of the client that made the change, so it identifies the container.
AUDIT = """
CREATE TABLE IF NOT EXISTS loadtest_audit (
    id bigserial PRIMARY KEY, task_id text NOT NULL, old_status text, new_status text NOT NULL,
    claim text, attempt int, worker inet DEFAULT inet_client_addr(), at timestamptz DEFAULT clock_timestamp());
CREATE INDEX IF NOT EXISTS loadtest_audit_task ON loadtest_audit (task_id);
CREATE OR REPLACE FUNCTION loadtest_note() RETURNS trigger AS $$ BEGIN
    INSERT INTO loadtest_audit (task_id, old_status, new_status, claim, attempt)
    VALUES (NEW.id, OLD.status, NEW.status, coalesce(NEW.worker_id, OLD.worker_id), NEW.attempt);
    RETURN NEW; END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS loadtest_note ON tasks;
CREATE TRIGGER loadtest_note AFTER UPDATE OF status ON tasks FOR EACH ROW EXECUTE FUNCTION loadtest_note();
"""


def docker(*args: str, check: bool = True, env: dict | None = None) -> str:
    result = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            env={**os.environ, **(env or {})})  # fmt: skip
    if check and result.returncode:
        raise SystemExit(f"docker {' '.join(args[:4])} failed: {result.stderr.strip()[-600:]}")
    return result.stdout.strip()


def compose(*args: str, env: dict | None = None) -> str:
    return docker("compose", "-f", "docker-compose.loadtest.yml", *args, env=env)


def connect() -> psycopg.Connection:
    connection = psycopg.connect(POSTGRES, autocommit=True)
    name = connection.execute("SELECT current_database()").fetchone()[0]
    if name != DATABASE:
        raise SystemExit(f"Refusing to run against the database {name}")
    return connection


def cache() -> redis.Redis:
    return redis.Redis(host="127.0.0.1", port=16381, decode_responses=True)


def workers() -> list[str]:
    names = docker("ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}",
                   "--filter", "label=com.docker.compose.service=worker", "--format", "{{.Names}}")  # fmt: skip
    return sorted(names.split())


def set_workers(count: int, delay: float = 0) -> None:
    """Start exactly this many new workers and wait until each one is ready."""
    for name in workers():
        docker("rm", "-f", name)
    cache().delete(*(cache().keys("agentforge:worker:*") or ["none"]))
    compose("up", "-d", "--no-build", "--scale", f"worker={count}", env={"MOCK_LLM_DELAY_SECONDS": str(delay)})
    deadline = time.time() + 90
    while len(cache().keys("agentforge:worker:*")) < count:
        if time.time() > deadline:
            raise SystemExit("The workers did not start")
        time.sleep(0.5)


def reset(db: psycopg.Connection) -> None:
    db.execute(AUDIT)
    db.execute("TRUNCATE loadtest_audit, dead_letters, stored_records, activity, task_steps, tasks, agents, users")
    db.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
    cache().flushdb()
    cache().save()  # Otherwise a killed Redis would come back with the queue of an earlier run.


class Client:
    """One signed-in user. Every task goes through the real API."""

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=API, timeout=60, limits=httpx.Limits(max_connections=32))
        user = {"email": "loadtest@example.com", "password": "loadtest-only", "full_name": "Load Test"}
        token = self._ok(self.http.post("/api/v1/auth/register", json=user))["access_token"]
        self.http.headers["authorization"] = f"Bearer {token}"

    @staticmethod
    def _ok(response: httpx.Response) -> dict:
        if response.status_code >= 300:
            raise SystemExit(f"{response.request.url.path} returned {response.status_code}: {response.text[:200]}")
        return response.json()

    def agent(self, name: str, tools: list[str], timeout: int = 30, retries: int = 2) -> str:
        body = {"name": name, "system_prompt": "Load test", "tools": tools, "provider": "mock",
                "timeout_seconds": timeout, "max_retries": retries}  # fmt: skip
        agent = self._ok(self.http.post("/api/v1/agents", json=body))["id"]
        self._ok(self.http.post(f"/api/v1/agents/{agent}/start"))
        return agent

    def submit(self, jobs: list[tuple[str, str]], concurrency: int = 16) -> tuple[list[str], dict[str, int]]:
        """Send (agent, text) jobs. Returns the ids the API accepted, and a count of every other answer."""
        accepted: list[str] = []
        errors: dict[str, int] = {}
        lock = threading.Lock()

        def send(job: tuple[str, str]) -> None:
            try:
                answer = self.http.post(f"/api/v1/agents/{job[0]}/tasks", json={"input": {"text": job[1]}})
                label = str(answer.status_code)
            except httpx.HTTPError as error:
                answer, label = None, type(error).__name__
            with lock:
                if label == "201":
                    accepted.append(answer.json()["id"])
                else:
                    errors[label] = errors.get(label, 0) + 1

        with ThreadPoolExecutor(concurrency) as pool:
            list(pool.map(send, jobs))
        return accepted, errors


def unfinished(db: psycopg.Connection) -> int:
    return db.execute("SELECT count(*) FROM tasks WHERE status <> ALL(%s)", [list(FINAL)]).fetchone()[0]


def wait_until_finished(db: psycopg.Connection, limit: float, tick=None) -> bool:
    deadline = time.time() + limit
    while time.time() < deadline:
        if tick:
            tick()
        if unfinished(db) == 0:
            return True
        time.sleep(1)
    return False


def spread(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    if not ordered:
        return {"median": 0.0, "p95": 0.0, "max": 0.0}
    p95 = ordered[max(0, -(-len(ordered) * 95 // 100) - 1)]
    return {"median": round(statistics.median(ordered), 3), "p95": round(p95, 3), "max": round(ordered[-1], 3)}


def machine(app_commit: str | None = None) -> dict:
    """What the numbers were measured on. Names no other project on this computer."""
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    cpu = platform.processor()
    if platform.system() == "Windows":
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "$c=Get-CimInstance Win32_Processor; $m=Get-CimInstance Win32_ComputerSystem;"
                              "'{0}|{1}|{2}' -f $c.Name.Trim(),$c.NumberOfCores,[math]::Round($m.TotalPhysicalMemory/1GB,1)"],
                             capture_output=True, text=True).stdout.strip()  # fmt: skip
        name, cores, memory = out.split("|")
        cpu = f"{name}, {cores} cores, {memory} GB RAM"
    info = json.loads(docker("info", "--format", '{"cpus":{{.NCPU}},"memory":{{.MemTotal}},"version":"{{.ServerVersion}}"}'))
    names = docker("ps", "--format", "{{.Names}}").split()
    return {
        "cpu": cpu,
        "os": platform.platform(),
        "docker": info["version"],
        "docker_cpus": info["cpus"],
        "docker_memory_gb": round(info["memory"] / 2**30, 1),
        "other_containers_running": sum(not name.startswith(PROJECT) for name in names),
        "images": ["postgres:16-alpine", "redis:7-alpine", "python:3.12-slim"],
        "commit": app_commit or head,
        "app_code_changed_since_commit": bool(subprocess.run(["git", "status", "--porcelain", "backend/app"], cwd=ROOT,
                                                             capture_output=True, text=True).stdout.strip()),
        "date": time.strftime("%Y-%m-%d"),
    }


def cpu_seconds(service: str) -> float:
    text = docker("exec", f"{PROJECT}-{service}-1", "cat", "/sys/fs/cgroup/cpu.stat")
    return int(re.search(r"usage_usec (\d+)", text)[1]) / 1e6


def save(folder: str, name: str, data: dict) -> Path:
    path = ROOT / "docs" / "test-results" / folder / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=1)
    # Keep each long list of numbers on one line.
    text = re.sub(r"\[\s+([-\d.,\s]+?)\s+\]", lambda m: "[" + re.sub(r"\s+", "", m[1]) + "]", text)
    path.write_text(text + "\n", encoding="utf-8")
    return path
