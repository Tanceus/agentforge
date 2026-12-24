import re
from pathlib import Path

CONF = (Path(__file__).resolve().parents[2] / "frontend" / "nginx.conf").read_text(encoding="utf-8")


def _location(selector: str) -> str:
    match = re.search(rf"location {re.escape(selector)} \{{(.*?)\}}", CONF, re.DOTALL)
    assert match, selector
    return match.group(1)


def test_metrics_are_not_public():
    assert _location("= /metrics").strip() == "return 404;"
    assert "/metrics;" not in CONF.replace("location = /metrics", "")
