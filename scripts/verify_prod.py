"""Check a running production stack from the outside. Exits non-zero if any check fails.

Needs demo mode on. Uses some of the demo account's daily tasks. Deletes nothing, except with
--reset, which makes the demo account's scheduled reset happen now.
"""

import argparse
import json
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CADDY = "172.30.250.2"
VISITORS = ("agentforge-verify-a", "agentforge-verify-b")
# Runs inside a container, so each container is a visitor with its own address.
VISIT = """
import http.client, json, ssl, sys
site, count = sys.argv[1], int(sys.argv[2])
connection = http.client.HTTPSConnection(site, context=ssl._create_unverified_context(), timeout=20)
for index in range(count):
    connection.request("POST", "/api/v1/auth/login",
        json.dumps({"email": f"{sys.argv[3]}-{index}@example.com", "password": "wrong"}),
        {"content-type": "application/json", "x-forwarded-for": f"198.51.100.{index}"})
    response = connection.getresponse(); response.read(); print(response.status, end=" ")
"""
# Signs in as the demo does in a browser, then sends tasks until one is refused.
SEND = """
import http.client, json, ssl, sys
connection = http.client.HTTPSConnection(sys.argv[1], context=ssl._create_unverified_context(), timeout=20)
def call(method, path, body=None):
    connection.request(method, "/api/v1" + path, body and json.dumps(body), headers)
    response = connection.getresponse(); return response.status, json.loads(response.read())
headers = {"content-type": "application/json", "x-forwarded-for": "198.51.100.1"}
headers["authorization"] = "Bearer " + call("POST", "/auth/demo")[1]["access_token"]
agent = call("GET", "/agents?q=Support+Triage")[1]["items"][0]["id"]
sent = 0
for index in range(int(sys.argv[2])):
    status, answer = call("POST", f"/agents/{agent}/tasks", {"input": {"text": f"visitor {index}"}})
    if status != 201:
        print(sent, answer["error"]["code"]); break
    sent += 1
else:
    print(sent, "none")
"""
# Runs inside the API container. Adds a second user with data, then prints a digest of every row they own.
OTHER = """
import hashlib, sys
from sqlalchemy import select, update
from datetime import timedelta
from app.database import SessionLocal
from app.models import Activity, Agent, StoredRecord, Task, TaskStep, User
from app.services.demo import build_demo_agent
from app.timeutils import utcnow
db = SessionLocal()
email = "verify-other@example.com"
user = db.scalar(select(User).where(User.email == email))
if user is None:
    user = User(email=email, password_hash="cannot sign in", full_name="Other", role="user"); db.add(user); db.flush()
    agent = build_demo_agent(user.id); db.add(agent); db.flush()
    task = Task(agent_id=agent.id, owner_id=user.id, idempotency_key="k", title="Other", input={}, input_text="",
                status="completed", max_retries=0); db.add(task); db.flush()
    db.add(StoredRecord(owner_id=user.id, agent_id=agent.id, task_id=task.id, collection="other", data={"a": 1}))
    db.add(Activity(owner_id=user.id, agent_id=agent.id, task_id=task.id, event_type="x", message="x", details={},
                    created_at=utcnow() - timedelta(days=1)))
    db.commit()
if sys.argv[1] == "due":
    db.execute(update(User).where(User.is_demo).values(demo_reset_at=utcnow() - timedelta(days=30))); db.commit()
rows = [[str(getattr(row, c.key)) for c in model.__table__.columns]
        for model in (Agent, Task, StoredRecord, Activity) for row in db.scalars(select(model).where(model.owner_id == user.id))]
print(len(rows), hashlib.sha256(repr(sorted(rows)).encode()).hexdigest())
"""

failures = 0


def check(name: str, passed: bool, detail: object = "") -> None:
    global failures
    failures += not passed
    print("PASS" if passed else "FAIL", name, f"[{detail}]" if detail != "" else "", flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


class Site:
    def __init__(self, address: str) -> None:
        self.address = address
        context = ssl.create_default_context()
        if address.endswith(".localhost"):
            # Caddy signs local names itself, and some systems cannot look them up.
            context = ssl._create_unverified_context()
            lookup = socket.getaddrinfo
            socket.getaddrinfo = lambda host, *rest, **kw: lookup(
                "127.0.0.1" if host == address else host, *rest, **kw
            )
        self.opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=context))

    def call(self, method: str, path: str, body: dict | None = None, token: str | None = None, scheme: str = "https"):
        headers = {"content-type": "application/json"}
        if token:
            headers["authorization"] = f"Bearer {token}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"{scheme}://{self.address}{path}", data, headers, method=method)
        try:
            response = self.opener.open(request, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        raw = response.read().decode()
        is_json = "json" in response.headers.get("content-type", "")
        return response.status, json.loads(raw) if is_json and raw else raw, response.headers

    def wait_ready(self) -> None:
        deadline = time.time() + 240
        while time.time() < deadline:
            try:
                if self.call("GET", "/ready")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(1)
        raise SystemExit("The stack did not become ready")


def docker(*args: str) -> str:
    result = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def check_visitors(site: str, daily_cap: int) -> None:
    image = docker("inspect", "-f", "{{.Config.Image}}", "agentforge-prod-api-1").strip()
    try:
        for name in VISITORS:
            docker("run", "-d", "--rm", "--name", name, "--network", "agentforge-prod_edge",
                   "--add-host", f"{site}:{CADDY}", "--entrypoint", "sleep", image, "300")  # fmt: skip

        def visit(name: str, count: int, label: str) -> list[str]:
            return docker("exec", name, "python", "-c", VISIT, site, str(count), label).split()

        def send(name: str, count: int) -> list[str]:
            return docker("exec", name, "python", "-c", SEND, site, str(count)).split()

        used = send(VISITORS[0], daily_cap + 1)
        check("one demo visitor is stopped at the daily cap", used == [str(daily_cap), "daily_limit"], " ".join(used))
        other = send(VISITORS[1], 1)
        check("another demo visitor can still send a task", other == ["1", "none"], " ".join(other))

        # Limits reset every clock minute, so try again if a round crosses into the next one.
        for attempt in range(3):
            first = visit(VISITORS[0], 45, f"a{attempt}")
            second = visit(VISITORS[1], 1, f"b{attempt}")
            again = visit(VISITORS[0], 1, f"c{attempt}")
            if again == ["429"]:
                break
        check("forged X-Forwarded-For does not avoid the limit", "429" in first and again == ["429"],
              f"{first.count('401')} allowed, {first.count('429')} blocked")  # fmt: skip
        check("a second visitor is not affected", second == ["401"] and again == ["429"], f"{second[0]}, not 429")
    finally:
        subprocess.run(["docker", "rm", "-f", *VISITORS], capture_output=True)


def check_reset(site: Site, compose: tuple[str, ...], token: str) -> None:
    def items(path: str) -> list[dict]:
        return site.call("GET", f"/api/v1/{path}", token=token)[1]["items"]

    def other(action: str) -> str:
        return docker(*compose, "exec", "-T", "api", "python", "-c", OTHER, action).strip()

    before = other("add")
    old = {row["id"] for path in ("agents", "tasks", "records") for row in items(path)}
    agent = items("agents?q=Support+Triage")[0]["id"]
    # Make the reset due while tasks are still running.
    sent = [
        site.call("POST", f"/api/v1/agents/{agent}/tasks", {"input": {"text": f"running {n}"}}, token)[0]
        for n in range(8)
    ]
    other("due")
    for _ in range(90):
        tasks = items("tasks")
        if len(tasks) == 1 and tasks[0]["status"] == "completed":
            break
        time.sleep(1)
    agents, records = items("agents"), items("records")
    found = f"{len(agents)} agent, {len(tasks)} task, {len(records)} record; {sent.count(201)} tasks were sent just before"
    names = [row["name"] for row in agents] + [row["title"] for row in tasks]
    restored = names == ["Support Triage", "Urgent billing login"] and len(records) == 1
    check("reset restores the example agent and task", restored, found)
    check("reset removes the old data", not old & {row["id"] for row in agents + tasks + records}, f"{len(old)} old rows")
    after = other("add")
    check("reset leaves another user's data unchanged", before == after, f"{after.split()[0]} rows compared")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env.production")
    parser.add_argument("--restart", action="store_true", help="restart every container and check the data again")
    parser.add_argument("--reset", action="store_true", help="also reset the demo account. Deletes its data")
    args = parser.parse_args()
    lines = Path(args.env_file).read_text(encoding="utf-8").splitlines()
    env = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    compose = ("compose", "--env-file", str(Path(args.env_file).resolve()), "-f", "docker-compose.prod.yml")
    address = env["SITE_ADDRESS"].strip()
    site = Site(address)
    site.wait_ready()

    status, _, headers = site.call("GET", "/", scheme="http")
    check("HTTP redirects to HTTPS", status == 308 and headers["location"].startswith("https://"), status)
    check("dashboard loads over HTTPS", site.call("GET", "/")[0] == 200)
    check("/metrics is blocked", site.call("GET", "/metrics")[0] == 404)
    ports = {
        line.split()[0]
        for line in docker("ps", "--filter", "label=com.docker.compose.project=agentforge-prod",
                           "--format", "{{.Names}} {{.Ports}}").splitlines()
        if "->" in line
    }  # fmt: skip
    check("only Caddy publishes ports", ports == {"agentforge-prod-caddy-1"}, ", ".join(sorted(ports)))

    email = env.get("DEMO_USER_EMAIL", "").strip() or "demo@example.com"
    login = {"email": email, "password": env["DEMO_USER_PASSWORD"].strip()}
    status, session, _ = site.call("POST", "/api/v1/auth/login", login)
    check("demo login", status == 200, status)
    if status != 200:
        raise SystemExit("Cannot continue without the demo account")
    token = session["access_token"]
    default_admin = {"email": "admin@example.com", "password": "AdminPass123!"}
    check("no default admin account", site.call("POST", "/api/v1/auth/login", default_admin)[0] == 401)

    status, answer, _ = site.call("POST", "/api/v1/auth/demo")
    check("Try the demo signs in without a password", status == 200 and answer["user"]["is_demo"], status)
    page = site.call("GET", "/")[1]
    files = re.findall(r'(?:src|href)="(/[^"]+[.](?:js|css))"', page)
    config = site.call("GET", "/api/v1/config")[1]
    public = page + json.dumps(config) + "".join(str(site.call("GET", name)[1]) for name in files)
    check("the demo password is not in the dashboard", "Try the demo" in public and login["password"] not in public,
          f"{len(files)} files, {len(public)} characters")  # fmt: skip
    expected = {"demo": True}
    for name, setting in (("registration", "REGISTRATION_ENABLED"), ("http_tool", "HTTP_TOOL_ENABLED")):
        expected[name] = env.get(setting, "false").strip() == "true"
    check("the dashboard is told what is off", config == expected, json.dumps(config))

    if env.get("REGISTRATION_ENABLED", "false").strip() != "true":
        new_user = {"email": "verify@example.com", "password": "password123", "full_name": "Verify"}
        status, answer, _ = site.call("POST", "/api/v1/auth/register", new_user)
        check("registration is closed", status == 403, f"{status} {answer['error']['message']}")

    agents = site.call("GET", "/api/v1/agents?q=Support+Triage", token=token)[1]["items"]
    agent = f"/api/v1/agents/{agents[0]['id']}"
    text = "Urgent: customer cannot log in to the billing portal"
    status, task, _ = site.call("POST", f"{agent}/tasks", {"input": {"text": text}}, token)
    path = f"/api/v1/tasks/{task.get('id')}"
    for _ in range(60):
        if status != 201 or task["status"] in ("completed", "failed"):
            break
        time.sleep(0.5)
        task = site.call("GET", path, token=token)[1]
    records = f"/api/v1/records?task_id={task.get('id')}"
    stored = site.call("GET", records, token=token)[1]
    check("triage task completes", task.get("status") == "completed", (task.get("result") or {}).get("summary"))
    check("triage task stored one record", stored["total"] == 1, stored["total"])

    password = {"current_password": login["password"], "new_password": "changed-by-verify"}
    new_agent = {"name": "x", "system_prompt": "x", "tools": ["branch"], "provider": "openai"}
    for name, method, target, body in (
        ("change password", "POST", "/api/v1/auth/change-password", password),
        ("change profile", "PATCH", "/api/v1/auth/me", {"full_name": "Changed"}),
        ("create an openai agent", "POST", "/api/v1/agents", new_agent),
        ("switch an agent to openai", "PATCH", agent, {"provider": "openai"}),
        ("read the admin overview", "GET", "/api/v1/admin/overview", None),
    ):
        status, answer, _ = site.call(method, target, body, token)
        check(f"demo user cannot {name}", status == 403, f"{status} {answer['error']['message']}")

    if env.get("HTTP_TOOL_ENABLED", "false").strip() != "true":
        web_agent = {"name": "x", "system_prompt": "x", "tools": ["http_request"]}
        status, answer, _ = site.call("POST", "/api/v1/agents", web_agent, token)
        check("http_request is off", status == 403, f"{status} {answer['error']['message']}")

    check_visitors(address, int(env.get("DEMO_DAILY_TASKS_PER_VISITOR", "").strip() or 15))

    if args.restart:
        docker(*compose, "restart")
        site.wait_ready()
        check("after restart: the task is still there", site.call("GET", path, token=token)[1] == task)
        check("after restart: the record is still there", site.call("GET", records, token=token)[1] == stored)
        refreshed = site.call("POST", "/api/v1/auth/refresh", {"refresh_token": session["refresh_token"]})[0]
        check("after restart: the session is still valid", refreshed == 200, refreshed)
        states = docker(*compose, "ps", "-a", "--format", "{{.Service}} {{.State}}").split("\n")
        running = [line for line in states if line.endswith(" running")]
        check("after restart: every service is running", len(running) == 8, f"{len(running)} of 8")

    if args.reset:
        check_reset(site, compose, token)

    print(f"{failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
