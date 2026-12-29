"""Kill random workers in the middle of tasks and restart Redis, then prove that no work was lost.

Each round sends 200 tasks to 4 workers. Half of the tasks save a record. It kills workers with SIGKILL until
10 kills are confirmed to have hit a running task, and once kills Redis too, which loses the queue.
Start the stack as described in load_test.py, then: python scripts/crash_test.py --label after
Every run deletes all data in that stack.
"""

import argparse
import random
import sys
import time

from loadtest_stack import (
    PROJECT, QUEUE, Client, cache, connect, docker, machine, reset, save, set_workers, unfinished, wait_until_finished, workers,
)  # fmt: skip
from task_checker import check, problems

# A dead worker's task still says "running" until its lease expires. So a claim counts only if this container
# made it after it last started. Otherwise a second kill of the same worker would seem to hit a task again.
RUNNING_ON = """
SELECT t.id, t.worker_id, t.attempt, (SELECT count(*) FROM task_steps s WHERE s.task_id = t.id)
FROM tasks t JOIN LATERAL (
    SELECT worker, at FROM loadtest_audit a WHERE a.task_id = t.id AND a.new_status = 'running' ORDER BY a.id DESC LIMIT 1
) claim ON true
WHERE t.status = 'running' AND claim.worker = %s::inet AND claim.at > %s::timestamptz
"""


def address(name: str) -> str:
    return docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name)


def kill_one(db, started: float) -> dict | None:
    """SIGKILL a random busy worker. Returns None if its task finished before the kill landed."""
    name = random.choice(workers())
    where = address(name)
    if not where:
        return None
    since = docker("inspect", "-f", "{{.State.StartedAt}}", name)
    deadline = time.time() + 5
    while not (task := db.execute(RUNNING_ON, [where, since]).fetchone()):
        if time.time() > deadline:
            return None
        time.sleep(0.02)
    docker("kill", "--signal", "KILL", name)
    # The worker is dead now. If the same claim still owns the task, the kill hit it mid-task.
    owner = db.execute("SELECT status, worker_id FROM tasks WHERE id = %s", [task[0]]).fetchone()
    code = docker("inspect", "-f", "{{.State.ExitCode}}", name)
    docker("start", name)
    if owner != ("running", task[1]) or code != "137":
        return None
    return {"at_seconds": round(time.time() - started, 1), "worker": name.removeprefix(PROJECT + "-"), "task": task[0],
            "claim": task[1], "attempt": task[2], "steps_saved_before_kill": task[3], "exit_code": int(code)}  # fmt: skip


def kill_redis(db, started: float) -> dict:
    name = f"{PROJECT}-redis-1"
    before = cache().llen(QUEUE)
    docker("kill", "--signal", "KILL", name)
    code = docker("inspect", "-f", "{{.State.ExitCode}}", name)
    docker("start", name)
    while True:
        try:
            after = cache().llen(QUEUE)
            break
        except Exception:  # Still starting.
            time.sleep(0.05)
    waiting = db.execute("SELECT count(*) FROM tasks WHERE status IN ('pending', 'queued')").fetchone()[0]
    return {"at_seconds": round(time.time() - started, 1), "exit_code": int(code), "queue_before": before,
            "queue_after": after, "tasks_waiting_in_postgres": waiting}  # fmt: skip


def run(count: int, kills: int, delay: float, limit: float, seed: int) -> dict:
    random.seed(seed)
    db = connect()
    set_workers(4, delay)
    reset(db)
    client = Client()
    # A short lease, so a dead worker's task is recovered within seconds.
    recorder = client.agent("Recorder", ["text_transform", "branch", "store_record"], timeout=5, retries=3)
    plain = client.agent("Plain", ["text_transform", "branch"], timeout=5, retries=3)
    started = time.time()
    accepted, errors = client.submit([(recorder if n % 2 else plain, f"Urgent: crash test message {n}") for n in range(count)])
    confirmed: list[dict] = []
    missed, redis_restart = 0, None
    while len(confirmed) < kills and unfinished(db):
        if len(confirmed) == kills // 2 and redis_restart is None:
            redis_restart = kill_redis(db, started)
        hit = kill_one(db, started)
        confirmed += [hit] if hit else []
        missed += hit is None
        time.sleep(random.uniform(0.5, 2.0))
    finished = wait_until_finished(db, limit)
    took = time.time() - started
    outcome = {
        row[0]: {"final_status": row[1], "final_attempt": row[2], "records": row[3]}
        for row in db.execute(
            "SELECT id, status, attempt, (SELECT count(*) FROM stored_records r WHERE r.task_id = t.id) FROM tasks t WHERE id = ANY(%s)",
            [[kill["task"] for kill in confirmed]],
        )
    }
    for kill in confirmed:
        kill.update(outcome[kill["task"]])
    statuses = dict(db.execute("SELECT status, count(*) FROM tasks GROUP BY status").fetchall())
    recovered = db.execute("SELECT count(*) FROM activity WHERE event_type = 'task.recovered'").fetchone()[0]
    return {
        "tasks": count,
        "workers": 4,
        "seed": seed,
        "mock_delay_seconds": delay,
        "accepted": len(accepted),
        "request_errors": errors,
        "seconds": round(took, 1),
        "all_finished_in_time": finished,
        "statuses": statuses,
        "records": db.execute("SELECT count(*) FROM stored_records").fetchone()[0],
        "tasks_recovered": recovered,
        "kills_confirmed_mid_task": len({kill["claim"] for kill in confirmed}),
        "kills_after_the_task_finished": missed,
        "redis_restart": redis_restart,
        "problems": problems(check(db, accepted, {recorder})),
        "kills": confirmed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True, help="results go to docs/test-results/crash-LABEL")
    parser.add_argument("--tasks", type=int, default=200)
    parser.add_argument("--kills", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0.25, help="seconds each mock model call takes")
    parser.add_argument("--limit", type=float, default=300, help="seconds after the last kill before a run counts as stuck")
    parser.add_argument("--app-commit", help="the commit the image was built from, if it is not the current one")
    args = parser.parse_args()
    folder, failed = f"crash-{args.label}", 0
    save(folder, "machine", machine(args.app_commit))
    for number in range(1, args.rounds + 1):
        result = run(args.tasks, args.kills, args.delay, args.limit, seed=number)
        save(folder, f"run-{number}", result)
        bad = bool(
            result["problems"] or result["request_errors"] or not result["all_finished_in_time"]
            or result["kills_confirmed_mid_task"] != args.kills or not result["redis_restart"]
        )  # fmt: skip
        failed += bad
        print(
            f"{'FAIL' if bad else 'PASS'} run {number}: {result['accepted']} accepted, {result['statuses']}, "
            f"{result['kills_confirmed_mid_task']} kills confirmed mid-task, {result['tasks_recovered']} recovered, "
            f"redis queue {result['redis_restart'] and (result['redis_restart']['queue_before'], result['redis_restart']['queue_after'])}, "
            f"{result['seconds']} s, problems {result['problems'] or 'none'}",
            flush=True,
        )
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
