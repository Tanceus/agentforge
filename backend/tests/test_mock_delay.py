"""The mock model can be slowed down for load and crash tests, but never in production."""

from pathlib import Path

import pytest
import yaml

from app.config import get_settings, validate_runtime_settings
from app.integrations.llm import MockLLM

ROOT = Path(__file__).resolve().parents[2]


def _call(monkeypatch):
    pauses = []
    monkeypatch.setattr("app.integrations.llm.time.sleep", pauses.append)
    MockLLM().complete([], [], 1, {"text": "x"}, "mock")
    return pauses


def test_mock_delay_is_off_by_default(monkeypatch):
    assert _call(monkeypatch) == []


def test_mock_delay_slows_each_call(monkeypatch):
    monkeypatch.setattr(get_settings(), "mock_llm_delay_seconds", 0.25)
    assert _call(monkeypatch) == [0.25]


def test_production_refuses_the_delay(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "mock_llm_delay_seconds", 0.25)
    validate_runtime_settings(settings)
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "jwt_secret", "k" * 40)
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://a:long-random@postgres/a")
    with pytest.raises(RuntimeError, match="MOCK_LLM_DELAY_SECONDS"):
        validate_runtime_settings(settings)
    # Even if the startup check were skipped, a call must not wait.
    assert _call(monkeypatch) == []


def test_loadtest_stack_is_separate_from_the_others():
    def load(name):
        return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))

    stack = load("docker-compose.loadtest.yml")
    others = [load("docker-compose.yml"), load("docker-compose.prod.yml")]
    ports = [port for service in stack["services"].values() for port in service.get("ports", [])]
    used = {port.split(":")[-2] for other in others for s in other["services"].values() for port in s.get("ports", [])}
    assert stack["name"] == "agentforge-loadtest"
    assert ports and all(port.startswith("127.0.0.1:") for port in ports)
    assert not used & {port.split(":")[-2] for port in ports}
    assert all("name" not in (volume or {}) and "external" not in (volume or {}) for volume in stack["volumes"].values())
    for other in others:
        for service in other["services"].values():
            assert "MOCK_LLM_DELAY_SECONDS" not in (service.get("environment") or {})
