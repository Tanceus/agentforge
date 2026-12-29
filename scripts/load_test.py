"""Send 1,000 tasks to 1, 2 and 4 workers, three times each, and save the raw results.

Start the stack first: docker compose -f docker-compose.loadtest.yml up -d --build --scale worker=0
Then, with the backend's Python: python scripts/load_test.py --label after
Every run deletes all data in that stack.
"""

import argparse
import sys
import time

from loadtest_stack import (
    QUEUE, Client, cache, connect, cpu_seconds, machine, reset, save, set_workers, spread, wait_until_finished,
)  # fmt: skip
from task_checker import check, problems

DATABASE_COUNTERS = "SELECT xact_commit, tup_returned, tup_fetched, tup_inserted, tup_updated FROM pg_stat_database WHERE datname = current_database()"


def run(count: int, workers: int, delay: float, limit: float) -> dict:
    db = connect()
    set_workers(workers, delay)
    reset(db)
    client = Client()
    agent = client.agent("Triage", ["text_transform", "branch", "store_record"])
    db.execute("SELECT pg_stat_statements_reset()")
    before = db.execute(DATABASE_COUNTERS).fetchone()
    cpu, commands = cpu_seconds("postgres"), cache().info("stats")["total_commands_processed"]
    peak = {"queue_entries": 0, "waiting_tasks": 0}

    def sample() -> None:
        peak["queue_entries"] = max(peak["queue_entries"], cache().llen(QUEUE))
        waiting = db.execute("SELECT count(*) FROM tasks WHERE status IN ('pending', 'queued')").fetchone()[0]
        peak["waiting_tasks"] = max(peak["waiting_tasks"], waiting)

    started = time.time()
    accepted, errors = client.submit([(agent, f"Urgent: load test message {n}") for n in range(count)])
    submitted = time.time() - started
    finished = wait_until_finished(db, limit, sample)
    cpu, commands = cpu_seconds("postgres") - cpu, cache().info("stats")["total_commands_processed"] - commands
    time.sleep(1.5)  # PostgreSQL publishes its counters about once a second.
    after = db.execute(DATABASE_COUNTERS).fetchone()
    rows = db.execute(
        "SELECT extract(epoch FROM created_at)::float8, extract(epoch FROM started_at)::float8,"
        " extract(epoch FROM finished_at)::float8, status, attempt FROM tasks ORDER BY created_at"
    ).fetchall()
    top = db.execute(
        "SELECT left(regexp_replace(query, '\\s+', ' ', 'g'), 130), calls, rows, total_exec_time FROM pg_stat_statements "
        "WHERE query !~ 'loadtest_|pg_stat|count\\(\\*\\) FROM tasks WHERE status' ORDER BY total_exec_time DESC LIMIT 6"
    ).fetchall()
    done = [row for row in rows if row[1] and row[2]]
    first, last = min(row[0] for row in rows), max(row[2] for row in done)
    waits, totals = [row[1] - row[0] for row in done], [row[2] - row[0] for row in done]
    statuses: dict[str, int] = {}
    for row in rows:
        statuses[row[3]] = statuses.get(row[3], 0) + 1
    names = ("commits", "rows_read_by_scans", "rows_fetched_by_index", "rows_inserted", "rows_updated")
    found = problems(check(db, accepted, {agent}))
    return {
        "tasks": count,
        "workers": workers,
        "mock_delay_seconds": delay,
        "accepted": len(accepted),
        "request_errors": errors,
        "submit_seconds": round(submitted, 1),
        "all_finished_in_time": finished,
        "statuses": statuses,
        "retried_tasks": sum(row[4] > 0 for row in rows),
        "seconds_first_created_to_last_finished": round(last - first, 1),
        "tasks_per_second": round(len(done) / (last - first), 2),
        "wait_seconds": spread(waits),
        "total_seconds": spread(totals),
        "peak": peak,
        "database": {
            "cpu_seconds": round(cpu, 1),
            **{f"{name}_per_task": round((b - a) / count, 1) for name, a, b in zip(names, before, after)},
        },
        "redis_commands_per_task": round(commands / count, 1),
        "slowest_queries": [
            {"query": q, "calls": calls, "rows": n, "total_ms": round(ms)} for q, calls, n, ms in top
        ],
        "problems": found,
        "raw_wait_ms": [round(value * 1000) for value in waits],
        "raw_total_ms": [round(value * 1000) for value in totals],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True, help="results go to docs/test-results/load-LABEL")
    parser.add_argument("--tasks", type=int, default=1000)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0.02, help="seconds each mock model call takes")
    parser.add_argument("--limit", type=float, default=2400, help="seconds before a run counts as stuck")
    args = parser.parse_args()
    folder, failed = f"load-{args.label}", 0
    save(folder, "machine", machine())
    for number in range(1, args.rounds + 1):
        for workers in args.workers:
            result = run(args.tasks, workers, args.delay, args.limit)
            save(folder, f"workers-{workers}-run-{number}", result)
            bad = bool(result["problems"] or result["request_errors"] or not result["all_finished_in_time"])
            failed += bad
            wait, total = result["wait_seconds"], result["total_seconds"]
            print(
                f"{'FAIL' if bad else 'PASS'} run {number} workers={workers}: {result['tasks_per_second']} tasks/s, "
                f"wait {wait['median']}/{wait['p95']} s, total {total['median']}/{total['p95']} s (median/p95), "
                f"errors {result['request_errors'] or 0}, retried {result['retried_tasks']}, "
                f"db cpu {result['database']['cpu_seconds']} s, redis {result['redis_commands_per_task']}/task, "
                f"peak queue {result['peak']['queue_entries']}, problems {result['problems'] or 'none'}",
                flush=True,
            )
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
