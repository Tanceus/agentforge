import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(TEXT)
SERVICES = COMPOSE["services"]


def test_stack_is_complete_on_its_own():
    assert set(SERVICES) == {"caddy", "frontend", "api", "worker", "postgres", "redis", "prometheus", "grafana"}
    # A separate project name keeps it away from the development containers and database volume.
    assert COMPOSE["name"] == "agentforge-prod"
    assert all("image" in service or "build" in service for service in SERVICES.values())


def test_only_caddy_publishes_ports():
    published = {name for name, service in SERVICES.items() if "ports" in service or "network_mode" in service}
    assert published == {"caddy"}
    assert SERVICES["caddy"]["ports"] == ["80:80", "443:443", "443:443/udp"]


def test_databases_are_on_an_internal_network_only():
    assert COMPOSE["networks"]["data"]["internal"] is True
    for name in ("postgres", "redis"):
        assert SERVICES[name]["networks"] == ["data"], name


def test_application_runs_in_production_mode():
    for name in ("api", "worker"):
        assert SERVICES[name]["environment"]["ENVIRONMENT"] == "production", name


def test_required_values_have_no_default():
    for name in ("SITE_ADDRESS", "JWT_SECRET", "POSTGRES_PASSWORD", "GRAFANA_ADMIN_PASSWORD"):
        uses = re.findall(rf"\$\{{{name}([^}}]*)\}}", TEXT)
        assert uses, name
        # ":?" makes Compose stop when the value is missing or empty.
        assert all(use.startswith(":?") for use in uses), name


def test_only_the_worker_gets_the_llm_key():
    assert {name for name, service in SERVICES.items() if "LLM_API_KEY" in service.get("environment", {})} == {"worker"}


def test_api_and_worker_get_the_same_llm_controls():
    for name in ("LLM_PROVIDER", "LLM_MODEL", "LLM_OPENAI_ENABLED", "LLM_ALLOWED_MODELS", "LLM_MAX_TOKENS"):
        assert SERVICES["api"]["environment"][name] == SERVICES["worker"]["environment"][name], name
    assert SERVICES["api"]["environment"]["LLM_OPENAI_ENABLED"] == "${LLM_OPENAI_ENABLED:-false}"
    assert {"DAILY_TASKS_PER_USER", "DAILY_TASKS_TOTAL"} <= set(SERVICES["api"]["environment"])
