"""Print Markdown tables from the raw files in docs/test-results, so no number is copied by hand."""

import json
from pathlib import Path
from statistics import median

RESULTS = Path(__file__).resolve().parents[1] / "docs" / "test-results"


def runs(folder: str, pattern: str) -> list[dict]:
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted((RESULTS / folder).glob(pattern))]


def spread(values: list[float], digits: int = 1) -> str:
    """The middle of the three runs, then the lowest and highest."""
    low, high = min(values), max(values)
    return f"{median(values):,.{digits}f} ({low:,.{digits}f}–{high:,.{digits}f})"


def load_table() -> None:
    print("| Workers | Version | Tasks per second | Wait, median | Wait, p95 | Total, median | Total, p95 |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for workers in (1, 2, 4):
        for label in ("before", "after"):
            found = runs(f"load-{label}", f"workers-{workers}-run-*.json")
            cells = [spread([run["tasks_per_second"] for run in found], 2)]
            for name in ("wait_seconds", "total_seconds"):
                cells += [f"{spread([run[name][part] for run in found])} s" for part in ("median", "p95")]
            print(f"| {workers} | {label} | {' | '.join(cells)} |")


def cost_table() -> None:
    print("| Workers | Version | Most queue entries | Redis commands per task | Rows scanned per task | PostgreSQL CPU | Errors |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for workers in (1, 2, 4):
        for label in ("before", "after"):
            found = runs(f"load-{label}", f"workers-{workers}-run-*.json")
            cells = [
                spread([run["peak"]["queue_entries"] for run in found], 0),
                spread([run["redis_commands_per_task"] for run in found], 0),
                spread([run["database"]["rows_read_by_scans_per_task"] for run in found], 0),
                f"{spread([run['database']['cpu_seconds'] for run in found], 0)} s",
                str(sum(sum(run["request_errors"].values()) + sum(run["problems"].values()) for run in found)),
            ]
            print(f"| {workers} | {label} | {' | '.join(cells)} |")


def crash_table() -> None:
    print("| Version | Run | Accepted | Completed | Failed | Kills mid-task | Attempts not counted | Queue entries lost with Redis | Lost, repeated or duplicated |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for label in ("before", "after"):
        for number, run in enumerate(runs(f"crash-{label}", "run-*.json"), 1):
            kills: dict[str, list[dict]] = {}
            for kill in run["kills"]:
                kills.setdefault(kill["task"], []).append(kill)
            uncounted = sum(max(0, len(hits) - hits[0]["final_attempt"]) for hits in kills.values())
            other = sum(count for rule, count in run["problems"].items() if rule != "uncounted_attempt")
            redis = run["redis_restart"]
            print(
                f"| {label} | {number} | {run['accepted']} | {run['statuses'].get('completed', 0)} | {run['statuses'].get('failed', 0)} "
                f"| {run['kills_confirmed_mid_task']} | {uncounted} | {redis['queue_before'] - redis['queue_after']} | {other} |"
            )


if __name__ == "__main__":
    for title, table in (("Speed", load_table), ("Cost", cost_table), ("Crashes", crash_table)):
        print(f"\n### {title}\n")
        table()
