import re
from pathlib import Path

import yaml

from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
# Compose sets these itself, because they depend on its own network and proxy.
FIXED = {"DATABASE_URL", "REDIS_URL", "TRUST_PROXY"}


def _example_settings() -> set[str]:
    names = re.findall(r"^([A-Z_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.MULTILINE)
    return {name for name in names if name.lower() in Settings.model_fields} - FIXED


def test_every_documented_setting_reaches_the_api():
    environment = COMPOSE["services"]["api"]["environment"]
    ignored = {name for name in _example_settings() if f"${{{name}:-" not in str(environment.get(name))}
    assert ignored == set()


def test_worker_receives_the_settings_it_uses():
    environment = COMPOSE["services"]["worker"]["environment"]
    for name in ("LLM_TIMEOUT_SECONDS", "RETRY_BASE_SECONDS", "RETRY_MAX_SECONDS"):
        assert f"${{{name}:-" in str(environment.get(name)), name


def test_databases_are_published_on_localhost_only():
    for service in ("postgres", "redis"):
        for port in COMPOSE["services"][service]["ports"]:
            assert port.startswith("127.0.0.1:"), service
