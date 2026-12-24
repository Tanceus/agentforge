import pytest
from pydantic import ValidationError

from app.config import Settings, validate_runtime_settings


@pytest.mark.parametrize("value", ["prod", "staging", ""])
def test_unknown_environment_is_rejected(value):
    with pytest.raises(ValidationError):
        Settings(environment=value)


@pytest.mark.parametrize("value", ["production", "Production", " PRODUCTION "])
def test_production_checks_ignore_case_and_spaces(value):
    settings = Settings(environment=value, jwt_secret="change-me")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_runtime_settings(settings)


GOOD_SECRET = "k" * 40


def _production(**overrides):
    values = {
        "environment": "production",
        "jwt_secret": GOOD_SECRET,
        "database_url": "postgresql+psycopg://agentforge:a-long-random-password@postgres:5432/agentforge",
        "seed_demo": False,
    }
    return Settings(**{**values, **overrides})


def test_complete_production_settings_are_accepted():
    validate_runtime_settings(_production())


@pytest.mark.parametrize("secret", ["", "short", "dev-only-change-me-agentforge-secret"])
def test_production_rejects_a_missing_or_weak_jwt_secret(secret):
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_runtime_settings(_production(jwt_secret=secret))


@pytest.mark.parametrize("login", ["agentforge", "agentforge:", "agentforge:agentforge"])
def test_production_rejects_a_missing_or_default_database_password(login):
    with pytest.raises(RuntimeError, match="database password"):
        validate_runtime_settings(_production(database_url=f"postgresql+psycopg://{login}@postgres:5432/agentforge"))
