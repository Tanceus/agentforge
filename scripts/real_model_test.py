"""Run 10 varied tasks on a real model and save every success and failure.

    docker compose -f docker-compose.realmodel.yml up -d --build
    python scripts/real_model_test.py

Request limits: the app makes at most 8 model calls for each task. This script sends one task at a time, allows
no retries, and starts each task at least 60 seconds after the last one ended. So any minute has at most 8
requests, and the whole run has at most 81. The worker's log gives the exact number.
"""

import argparse
import json
import re
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:18012"
WORKER = "agentforge-realmodel-worker-1"
MODEL = "gemini-3.5-flash-lite"
MOST_REQUESTS, GAP = 100, 60
PROMPT = "Do the task using your tools. Use only the tools you need, then answer in one or two short sentences."
ALL = ["text_transform", "branch", "store_record"]
TASKS = [
    ("Classify urgent", ALL, "Classify the urgency of this message: 'Critical outage, nobody can log in.'", ["text_transform"]),
    ("Classify normal", ALL, "Classify the urgency of this message: 'How do I change my avatar?'", ["text_transform"]),
    ("Count words", ALL, "Use a tool to count the words in: 'The quick brown fox jumps over the lazy dog'", ["text_transform"]),
    ("Make a slug", ALL, "Use a tool to turn this title into a slug: 'Ten Tips for Better Sleep!'", ["text_transform"]),
    ("Keywords", ALL, "Extract keywords from: 'Refund requested because the blue jacket arrived with a broken zipper'", ["text_transform"]),
    ("Compare numbers", ALL, "Use the branch tool: is 42 greater than 17? Return 'yes' or 'no'.", ["branch"]),
    ("Save a contact", ALL, "Store a record in the collection 'contacts' with name 'Ada Example' and city 'London'.", ["store_record"]),
    ("Triage and save", ALL, "Classify the urgency of 'Urgent: payment failed twice', use branch to choose 'priority' if it is high or "
     "'standard' if not, then store the text and the choice in the collection 'triage'.", ["text_transform", "branch", "store_record"]),
    ("Two records", ALL, "Store two separate records in the collection 'fruit': one with name 'apple', one with name 'pear'.", ["store_record"]),
    ("No tool needed", ALL, "Reply with only the word 'ready'. Do not use any tool.", []),
]  # fmt: skip


def requests_sent() -> list[int]:
    """The status of every model request, from the worker's log. The log has the address but never the key."""
    result = subprocess.run(["docker", "logs", WORKER], capture_output=True, text=True, encoding="utf-8")
    log = result.stdout + result.stderr
    return [int(code) for code in re.findall(r"HTTP Request: POST https://generativelanguage\S+ .{0,3}HTTP/[\d.]+ (\d{3})", log)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", default="run", help="results go to docs/test-results/real-model/LABEL.json")
    parser.add_argument("--only", help="run just the task with this title")
    parser.add_argument("--already-used", type=int, default=0, help="requests sent earlier, which count towards the limit")
    args = parser.parse_args()
    tasks = [task for task in TASKS if args.only in (None, task[0])]
    http = httpx.Client(base_url=API, timeout=60)

    def call(method: str, path: str, body: dict | None = None) -> dict:
        response = http.request(method, f"/api/v1{path}", json=body)
        if response.status_code >= 300:
            raise SystemExit(f"{path} returned {response.status_code}: {response.text[:200]}")
        return response.json()

    user = {"email": f"real-{int(time.time())}@example.com", "password": "realmodel-only", "full_name": "Real Model Test"}
    http.headers["authorization"] = f"Bearer {call('POST', '/auth/register', user)['access_token']}"
    results, before = [], args.already_used
    for number, (title, tools, text, expected) in enumerate(tasks):
        if before + sum(r["requests"] for r in results) + 8 > MOST_REQUESTS:
            print("Stopping: the next task could pass the request limit")
            break
        if number:
            time.sleep(GAP)
        body = {"name": title, "system_prompt": PROMPT, "tools": tools, "provider": "openai", "model": MODEL,
                "max_retries": 0, "timeout_seconds": 120}  # fmt: skip
        agent = call("POST", "/agents", body)["id"]
        call("POST", f"/agents/{agent}/start")
        sent = requests_sent()
        task = call("POST", f"/agents/{agent}/tasks", {"title": title, "input": {"text": text}})
        while task["status"] not in ("completed", "failed", "cancelled"):
            time.sleep(1)
            task = call("GET", f"/tasks/{task['id']}")
        time.sleep(1)
        codes = requests_sent()[len(sent):]
        used = [step["name"] for step in task["steps"] if step["kind"] == "tool"]
        records = call("GET", f"/records?task_id={task['id']}")["items"]
        result = {
            "task": title,
            "input": text,
            "status": task["status"],
            "expected_tools": expected,
            "tools_used": used,
            "used_expected_tools": sorted(set(used)) == sorted(expected),
            "answer": (task["result"] or {}).get("summary"),
            "error": task["error"],
            "steps": [{k: step[k] for k in ("name", "status", "input", "output", "error")} for step in task["steps"]],
            "records": [record["data"] for record in records],
            "requests": len(codes),
            "request_statuses": codes,
        }
        results.append(result)
        good = result["status"] == "completed" and result["used_expected_tools"]
        print(f"{'PASS' if good else 'FAIL'} {title}: {task['status']}, tools {used}, {len(codes)} requests {codes}, "
              f"answer {result['answer']!r}, error {task['error']!r}", flush=True)  # fmt: skip
    path = ROOT / "docs" / "test-results" / "real-model" / f"{args.label}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "date": time.strftime("%Y-%m-%d"),
        "model": MODEL,
        "completed": sum(r["status"] == "completed" for r in results),
        "completed_with_expected_tools": sum(r["status"] == "completed" and r["used_expected_tools"] for r in results),
        "tasks": len(results),
        "requests": sum(r["requests"] for r in results),
        "requests_before_this_run": before,
        "results": results,
    }
    path.write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "results"}))


if __name__ == "__main__":
    main()
