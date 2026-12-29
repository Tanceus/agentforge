"""Prove from PostgreSQL that no task was lost, finished twice, or saved the same record twice.

`python scripts/task_checker.py --self-test` plants each fault on purpose, confirms that check() reports
it, removes it, and confirms that check() is clean again. It needs the stack in docker-compose.loadtest.yml.
"""

import argparse
import json
import sys
import time

import psycopg

from loadtest_stack import FINAL, Client, connect, reset, save, set_workers, wait_until_finished


def check(db: psycopg.Connection, accepted: list[str], recording: set[str]) -> dict[str, list[str]]:
    """Return the ids that break each rule. `accepted` are the tasks the API answered 201 for.

    `recording` are the agents whose completed tasks must each have exactly one stored record.
    """

    def ids(query: str, *args: object) -> list[str]:
        return [row[0] for row in db.execute(query, args)]

    final = list(FINAL)
    return {
        "lost": ids("SELECT a FROM unnest(%s::text[]) a WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE id = a)", accepted),
        "not_finished": ids("SELECT id FROM tasks WHERE status <> ALL(%s)", final),
        "completed_twice": ids(
            "SELECT task_id FROM loadtest_audit WHERE new_status = 'completed' GROUP BY task_id HAVING count(*) > 1"
        ),
        # The app writes this event after the update, so it is a second, independent witness.
        "completed_event_twice": ids(
            "SELECT task_id FROM activity WHERE event_type = 'task.completed' GROUP BY task_id HAVING count(*) > 1"
        ),
        "changed_after_final_state": ids("SELECT DISTINCT task_id FROM loadtest_audit WHERE old_status = ANY(%s)", final),
        "completed_without_history": ids(
            "SELECT id FROM tasks t WHERE status = 'completed' AND NOT EXISTS "
            "(SELECT 1 FROM loadtest_audit a WHERE a.task_id = t.id AND a.new_status = 'completed')"
        ),
        # Every start after the first must have used an attempt, or a crashing task could run for ever.
        "uncounted_attempt": ids(
            "SELECT t.id FROM tasks t JOIN loadtest_audit a ON a.task_id = t.id AND a.new_status = 'running' "
            "GROUP BY t.id HAVING count(*) > t.attempt + 1"
        ),
        # Compares the content, not the key that the app uses to prevent duplicates.
        "duplicate_records": ids(
            "SELECT task_id FROM stored_records GROUP BY task_id, collection, data::jsonb HAVING count(*) > 1"
        ),
        "wrong_record_count": ids(
            "SELECT t.id FROM tasks t LEFT JOIN stored_records r ON r.task_id = t.id "
            "WHERE t.status = 'completed' GROUP BY t.id HAVING count(r.id) <> (t.agent_id = ANY(%s))::int",
            list(recording),
        ),
    }


def problems(found: dict[str, list[str]]) -> dict[str, int]:
    return {rule: len(ids) for rule, ids in found.items() if ids}


def self_test() -> dict:
    db = connect()
    set_workers(1)
    reset(db)
    client = Client()
    agent = client.agent("Recorder", ["text_transform", "store_record"])
    accepted, errors = client.submit([(agent, f"checker {n}") for n in range(20)])
    wait_until_finished(db, 60)
    set_workers(0)  # A running worker would repair the planted unfinished task.
    results = []

    def expect(name: str, wanted: set[str]) -> None:
        found = problems(check(db, accepted, {agent}))
        passed = set(found) == wanted
        results.append({"case": name, "expected": sorted(wanted), "reported": found, "passed": passed})
        print("PASS" if passed else "FAIL", name, "->", json.dumps(found) if found else "clean", flush=True)

    assert len(accepted) == 20 and not errors
    expect("healthy run", set())

    accepted.append("00000000-lost-task")
    expect("lost: accepted, but no row exists", {"lost"})
    accepted.pop()
    expect("lost task removed", set())

    victim = accepted[0]
    before = db.execute("SELECT max(id) FROM loadtest_audit").fetchone()[0]
    db.execute("ALTER TABLE tasks DISABLE TRIGGER loadtest_note")
    db.execute("UPDATE tasks SET status = 'queued' WHERE id = %s", [victim])
    expect("lost: accepted, but never finished", {"not_finished"})
    db.execute("UPDATE tasks SET status = 'completed' WHERE id = %s", [victim])
    db.execute("ALTER TABLE tasks ENABLE TRIGGER loadtest_note")
    expect("unfinished task removed", set())

    # The same statement a second worker would run if nothing guarded it.
    db.execute("UPDATE tasks SET status = 'completed' WHERE id = %s", [victim])
    expect("double completion", {"completed_twice", "changed_after_final_state"})
    db.execute("DELETE FROM loadtest_audit WHERE id > %s", [before])
    expect("double completion removed", set())

    db.execute("INSERT INTO loadtest_audit (task_id, old_status, new_status) VALUES (%s, 'running', 'running')", [victim])
    expect("a second start that used no attempt", {"uncounted_attempt"})
    db.execute("DELETE FROM loadtest_audit WHERE id > %s", [before])
    expect("second start removed", set())

    db.execute(
        "INSERT INTO stored_records (id, owner_id, agent_id, task_id, call_key, collection, data, created_at) "
        "SELECT 'planted', owner_id, agent_id, task_id, NULL, collection, data, now() FROM stored_records WHERE task_id = %s",
        [victim],
    )
    expect("duplicate record", {"duplicate_records", "wrong_record_count"})
    db.execute("DELETE FROM stored_records WHERE id = 'planted'")
    expect("duplicate record removed", set())
    return {"date": time.strftime("%Y-%m-%d"), "cases": results, "passed": all(case["passed"] for case in results)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", required=True)
    parser.parse_args()
    outcome = self_test()
    print("saved", save("checker", "self-test", outcome).name)
    sys.exit(0 if outcome["passed"] else 1)
