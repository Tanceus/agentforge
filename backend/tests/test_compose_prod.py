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
    assert {"DAILY_TASKS_PER_USER", "DAILY_TASKS_TOTAL", "DEMO_DAILY_TASKS_PER_VISITOR"} <= set(SERVICES["api"]["environment"])


def test_every_service_restarts_and_rotates_its_logs():
    for name, service in SERVICES.items():
        assert service["restart"] == "unless-stopped", name
        assert service["logging"] == {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}, name


def test_every_stateful_service_has_a_volume():
    for name, path in {
        "caddy": "/data",
        "postgres": "/var/lib/postgresql/data",
        "redis": "/data",
        "prometheus": "/prometheus",
        "grafana": "/var/lib/grafana",
    }.items():
        mounts = dict(volume.split(":")[:2][::-1] for volume in SERVICES[name]["volumes"])
        assert mounts[path] in COMPOSE["volumes"], name


def test_example_file_covers_every_setting_and_holds_no_secrets():
    example = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    values = dict(re.findall(r"^([A-Z_]+)=(.*)$", example, re.MULTILINE))
    assert set(re.findall(r"\$\{([A-Z_]+)", TEXT)) - {"LOG_LEVEL"} == set(values)
    secrets = ("JWT_SECRET", "POSTGRES_PASSWORD", "GRAFANA_ADMIN_PASSWORD", "DEMO_USER_PASSWORD", "LLM_API_KEY")
    assert {name: values[name] for name in secrets} == dict.fromkeys(secrets, "")
    # Anything that opens the server up or costs money starts switched off.
    assert (values["DEMO_MODE"], values["LLM_OPENAI_ENABLED"], values["LLM_PROVIDER"]) == ("false", "false", "mock")


def test_registration_is_closed_unless_opened():
    assert SERVICES["api"]["environment"]["REGISTRATION_ENABLED"] == "${REGISTRATION_ENABLED:-false}"


def test_http_tool_is_off_unless_turned_on():
    for name in ("api", "worker"):
        assert SERVICES[name]["environment"]["HTTP_TOOL_ENABLED"] == "${HTTP_TOOL_ENABLED:-false}", name


def test_worker_resets_the_demo_every_six_hours():
    assert SERVICES["worker"]["environment"]["DEMO_RESET_HOURS"] == "${DEMO_RESET_HOURS:-6}"
