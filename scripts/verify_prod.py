"""Check a running production stack from the outside. Exits non-zero if any check fails.

Needs demo mode on. Uses one of the demo account's daily tasks and never deletes anything.
"""

import argparse
import json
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


def check_rate_limits(site: str) -> None:
    image = docker("inspect", "-f", "{{.Config.Image}}", "agentforge-prod-api-1").strip()
    try:
        for name in VISITORS:
            docker("run", "-d", "--rm", "--name", name, "--network", "agentforge-prod_edge",
                   "--add-host", f"{site}:{CADDY}", "--entrypoint", "sleep", image, "300")  # fmt: skip

        def visit(name: str, count: int, label: str) -> list[str]:
            return docker("exec", name, "python", "-c", VISIT, site, str(count), label).split()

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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env.production")
    parser.add_argument("--restart", action="store_true", help="restart every container and check the data again")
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

    check_rate_limits(address)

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

    print(f"{failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
